"""deploy/fly/stg_deploy.sh with every outside tool replaced by a stub that logs its command line. Failure modes: a
rollback that repeats the grants (a failed schema dump then fails the rollback too); a normal deploy that reuses a
pushed image (SKIP_BUILD=1) and so skips the grants; a deploy to an app without the OPENAI_API_KEY secret that goes on
to build and replace the machine; and a model key check that a value of STG_SKIP_MODEL_KEY_CHECK other than exactly 1
leaves out, or that 1 does not; a deploy that goes on after the live check finds the page converter unlocked; a deploy
that waits for health with the replaced instance's heartbeat rows still in the database. Nothing here reaches Fly or a
database."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# What `fly secrets list --json` prints in flyctl v0.5.12: lower-case name, digest and status keys. The stub keeps that
# shape so the precheck is read against real output, not against whichever spelling the test author chose. The list
# names every ${NAME} processes.toml hands a process (and OPENAI_API_KEY), so the staging env check, which refuses a
# deploy while one is unset, lets these runs through to the steps they are about.
_NEEDED = {*re.findall(r"\$\{([A-Z_][A-Z0-9_]*)\}", (ROOT / "deploy/fly/processes.toml").read_text()), "OPENAI_API_KEY"}
SECRETS_WITH_OPENAI = json.dumps(
    [{"name": n, "digest": "3f9a1c5e7b2d4a60", "status": "Deployed"} for n in sorted(_NEEDED)]
)
SECRETS_WITHOUT_OPENAI = '[{"name":"DATABASE_URL","digest":"b7d20e91c4a85f13","status":"Deployed"}]'
_pin = re.search(r"^FROM \S*caddy:([^@\s]+)", (ROOT / "deploy/fly/Dockerfile").read_text(), re.M)
assert _pin, "deploy/fly/Dockerfile has no caddy pin"
CADDY_PIN = _pin[1]
# What check_converter_lockdown.py prints on the machine: one `ok` line, or one `FAIL` line per problem naming it, and
# exit 1. The stub answers it as `fail` when the test sets LOCKDOWN=fail.
LOCKDOWN_OK = "ok converter-lockdown: pid 41 runs as uid 10001, its environment is its own, /data is closed"
LOCKDOWN_FAIL = "FAIL converter-lockdown: environment has FLY_API_TOKEN, which its entry does not set"
STUBS = {
    "fly": 'echo "fly $*" >> "$LOG"\n'
    'case "$1 $2" in\n  "machine list") printf "m1\\nm2\\n" ;;\n'
    '  "ssh console") [ "$HEALTH" = up ] || exit 1\n'
    '    case "$*" in *check_ocr*) echo "ok ocr available" ;; *bake_plugins*) echo "ok plugins match" ;;\n'
    f'      *check_converter_lockdown*) if [ "$LOCKDOWN" = fail ]; then echo "{LOCKDOWN_FAIL}"; exit 1; fi\n'
    f'        echo "{LOCKDOWN_OK}" ;;\n'
    '      *) echo "ok processes" ;; esac ;;\n'
    '  "secrets list") if [ "$SECRETS" = missing ]; then\n'
    f"    echo '{SECRETS_WITHOUT_OPENAI}'\n  else\n    echo '{SECRETS_WITH_OPENAI}'\n  fi ;;\n"
    "esac\n",
    "docker": 'echo "docker $*" >> "$LOG"\n[ "$1" != port ] || echo 127.0.0.1:55432\n'
    'case "$*" in *pg_dump*) echo DUMP ;; esac\n',
    # check_caddyfile.sh uses a caddy on PATH only when its version is the Dockerfile's pin, else runs the pin under
    # docker (whose stub prints nothing, which the check reads as a refusal). The stub reports the pin as its version.
    "caddy": 'echo "caddy $*" >> "$LOG"\n'
    f'case "$1" in version) echo "v{CADDY_PIN} h1:stub" ;; *) echo "Valid configuration" ;; esac\n',
    "make": 'echo "make $*" >> "$LOG"\n',
    "psql": 'echo "psql $*" >> "$LOG"\n',
    "nc": "exit 0\n",
    # `python3 -c` (the secrets and port checks) runs for real. The two `python3 -` heredocs would call the public
    # origin: the login page check passes, and the signed-in request, the first step after the model key check, fails,
    # so a run ends there and nothing after it is stubbed.
    "python3": f'[ "$1" = - ] || exec "{sys.executable}" "$@"\ncat > /dev/null\n'
    'if [ -n "${STG_EMAIL+set}" ]; then echo "python3 sign-in" >> "$LOG"; exit 1; fi\n',
}


def run(tmp: Path, lab_migration: bool = False, **env: str) -> tuple[subprocess.CompletedProcess[str], str]:
    repo = tmp / "repo"
    (repo / "deploy/fly").mkdir(parents=True)
    # check_caddyfile.sh reads the caddy pin from the Dockerfile and validates the Caddyfile (with risk-lab.caddy beside
    # it) before the build; only the caddy it calls is a stub.
    for name in (
        "stg_deploy.sh",
        "stg_env.sh",
        "stg_db.sh",
        "fly.toml",
        "check_caddyfile.sh",
        "Dockerfile",
        "Caddyfile",
        "risk-lab.caddy",
        "processes.toml",
        "env.sh",
        "check_staging_env.py",
        "forget_replaced_instances.sql",
    ):
        shutil.copy(ROOT / "deploy/fly" / name, repo / "deploy/fly" / name)
    # The staging env check reads processes.toml, fly.toml and env.sh from the commit and loads the host from beside it.
    (repo / "deploy/host").mkdir()
    shutil.copy(ROOT / "deploy/host/ops_host.py", repo / "deploy/host/ops_host.py")
    # The model key check is `sh stg_model_keys.sh check`; the stub only logs that it was asked.
    (repo / "deploy/fly/stg_model_keys.sh").write_text('#!/bin/sh\necho "stg_model_keys ${1:-issue}" >> "$LOG"\n')
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git[:3], "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "x"], check=True)
    # origin/develop is what the deploy compares migrations with; a lab commit sits one past it.
    subprocess.run([*git, "update-ref", "refs/remotes/origin/develop", "HEAD"], check=True)
    if lab_migration:
        mig = repo / "services/kb-service/migrations/versions/20261206_1100_item_cards.py"
        mig.parent.mkdir(parents=True)
        mig.write_text("revision = '20261206_1100_item_cards'\n")
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", "lab"], check=True)
    bin_dir, conf = tmp / "bin", tmp / "conf"
    bin_dir.mkdir()
    conf.mkdir()
    for name, body in STUBS.items():
        (bin_dir / name).write_text("#!/bin/sh\n" + body)
        (bin_dir / name).chmod(0o755)
    (conf / "staging.env").write_text("STG_APP=stg-app\nSTG_DB_APP=stg-db\nSTG_APP_PREFIX=stg-\n")
    (conf / "staging-db-url.txt").write_text("postgresql://u:p@h:5432/d\n")
    log = tmp / "calls.log"
    log.touch()
    proc = subprocess.run(
        ["sh", str(repo / "deploy/fly/stg_deploy.sh")],
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(tmp),
            "OPS_STAGING_CONFIG": str(conf),
            "LOG": str(log),
            "STG_HEALTH_TIMEOUT": "0",
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return proc, log.read_text()


def test_rollback_swaps_the_image_and_checks_health_only(tmp_path: Path) -> None:
    proc, calls = run(tmp_path, STG_ROLLBACK="1", HEALTH="up")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "--build-only" not in calls
    assert "ssh console" in calls
    assert "fly deploy" not in calls, "a rollback ran the release command through fly deploy"
    for m in ("m1", "m2"):
        assert f"fly machine update {m} -a stg-app --image registry.fly.io/stg-app:" in calls, calls
    for step in ("docker run", "make -s", "psql", "fly proxy"):
        assert step not in calls, f"a rollback ran {step}:\n{calls}"
    assert "OCR" not in proc.stdout and "walk" not in proc.stdout


def test_deploy_of_a_pushed_image_still_applies_grants(tmp_path: Path) -> None:
    proc, calls = run(tmp_path, SKIP_BUILD="1", HEALTH="down")
    assert "--build-only" not in calls
    assert "docker run" in calls and "make -s" in calls and "psql" in calls, calls
    assert proc.returncode != 0  # stops at health: the stub machine never comes up


def test_a_deploy_forgets_the_heartbeats_of_the_instance_it_replaced_before_it_waits_for_health(tmp_path: Path) -> None:
    """Fails when the heartbeat rows of the replaced instance stay: documents-service reads one as a stopped server for
    an hour, so every deploy within an hour of the machine going idle fails its health step."""
    before = int(time.time())
    proc, calls = run(tmp_path, SKIP_BUILD="1", HEALTH="down")
    forget = [line for line in calls.splitlines() if "forget_replaced_instances.sql" in line]
    assert len(forget) == 1, calls
    assert int(re.search(r"-v replaced=(\d+)", forget[0]).group(1)) >= before - 1, forget  # type: ignore[union-attr]
    assert calls.index("forget_replaced_instances.sql") < calls.index("ssh console"), calls
    assert proc.returncode != 0  # the stub machine still never comes up


def test_a_deploy_without_the_openai_secret_stops_before_the_build_and_the_grants(tmp_path: Path) -> None:
    proc, calls = run(tmp_path, SECRETS="missing")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "OPENAI_API_KEY" in proc.stderr
    assert "fly deploy" not in calls and "docker run" not in calls, calls


def test_a_commit_with_a_migration_develop_lacks_never_reaches_the_shared_database(tmp_path: Path) -> None:
    # A lab branch once stamped staging's kb database with a revision no develop image knew; every develop deploy then
    # failed its migrate step with "Can't locate revision". The refusal comes before the build and the release command.
    proc, calls = run(tmp_path, lab_migration=True)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "20261206_1100_item_cards" in proc.stderr
    assert "fly deploy" not in calls and "--build-only" not in calls, calls


def test_a_rollback_to_a_lab_image_is_not_refused(tmp_path: Path) -> None:
    proc, _ = run(tmp_path, lab_migration=True, STG_ROLLBACK="1", HEALTH="up")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_a_deploy_allowed_new_migrations_snapshots_the_database_before_it_builds(tmp_path: Path) -> None:
    # STG_ALLOW_NEW_MIGRATIONS=1 lets a pull request head migrate the shared database; the copy comes first.
    proc, calls = run(tmp_path, lab_migration=True, STG_ALLOW_NEW_MIGRATIONS="1", HEALTH="down")
    assert "snapshot " in proc.stdout, proc.stdout + proc.stderr
    assert calls.index("pg_dump") < calls.index("--build-only"), calls
    assert list((tmp_path / "conf" / "staging-snapshots").glob("*.dump")), calls


def test_a_plain_deploy_takes_no_snapshot(tmp_path: Path) -> None:
    _, calls = run(tmp_path, HEALTH="down")
    assert "pg_dump" not in calls


@pytest.mark.parametrize(
    ("switch", "checks"),
    [(None, True), ("", True), ("0", True), ("true", True), ("11", True), ("1", False)],
    ids=["unset", "empty", "0", "true", "11", "exactly-1"],
)
def test_only_exactly_1_leaves_the_model_key_check_out_of_a_deploy(
    tmp_path: Path, switch: str | None, checks: bool
) -> None:
    # The check stops a deploy whose models-service does not know the keys the services present. Any value that is not
    # the one stg_db_reset.sh sets (an old export of 0 or true, a typo like 11) must leave it on.
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = str(s.getsockname()[1])
    extra = {} if switch is None else {"STG_SKIP_MODEL_KEY_CHECK": switch}
    proc, calls = run(tmp_path, HEALTH="up", STG_PROXY_PORT=port, **extra)
    # Both branches print this step line; without it a run that died earlier would pass the `exactly-1` row for free.
    assert "stg-deploy: model keys known to models-service took" in proc.stdout, proc.stdout + proc.stderr
    assert ("stg_model_keys check" in calls) is checks, calls


def test_a_deploy_stops_at_a_page_converter_the_live_check_finds_unlocked(tmp_path: Path) -> None:
    # The converter opens customers' files. Its lockdown (own account, no machine secrets, no way into /data) is read
    # from the live process after the machine is up, so a deploy that lost any of it must stop with the check's own FAIL
    # line. Every run here ends non-zero at the sign-in step, so the exit code proves nothing: the result line and a
    # later step's line (the login page check follows the converter check) are what is read.
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = str(s.getsockname()[1])
    (tmp_path / "locked").mkdir()
    (tmp_path / "unlocked").mkdir()
    locked, locked_calls = run(tmp_path / "locked", HEALTH="up", STG_PROXY_PORT=port)
    assert "check_converter_lockdown" in locked_calls, f"the deploy never ran the lockdown check:\n{locked_calls}"
    assert LOCKDOWN_OK in locked.stdout, locked.stdout + locked.stderr
    assert "stg-deploy: login page assets took" in locked.stdout, "a locked converter did not let the deploy go on"
    unlocked, _ = run(tmp_path / "unlocked", HEALTH="up", STG_PROXY_PORT=port, LOCKDOWN="fail")
    assert LOCKDOWN_FAIL in unlocked.stdout + unlocked.stderr, unlocked.stdout + unlocked.stderr
    assert "stg-deploy: login page assets took" not in unlocked.stdout, "the deploy went on past a FAIL line"
    assert unlocked.returncode != 0
