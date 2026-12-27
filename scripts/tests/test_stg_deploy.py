"""deploy/fly/stg_deploy.sh with every outside tool replaced by a stub that logs its command line. Failure modes: a
rollback that repeats the grants (a failed schema dump then fails the rollback too); a normal deploy that reuses a
pushed image (SKIP_BUILD=1) and so skips the grants; a deploy to an app without the OPENAI_API_KEY secret that goes on
to build and replace the machine; and a model key check that a value of STG_SKIP_MODEL_KEY_CHECK other than exactly 1
leaves out, or that 1 does not; a deploy that goes on after the live check finds the page converter unlocked; a deploy
that waits for health with the replaced instance's heartbeat rows still in the database; a rollback that replaces the
machine with an image that cannot start on the database (its schema ahead of the image's or behind it), or without
having been able to ask, or that is refused over a chain the older image does not have; a DRY=1 that changes something,
leaves out what it compared, or is taken for a real deploy; and a proxy to the database left open after the run. Nothing
here reaches Fly or a PostgreSQL server: the rollback's check runs for real against a SQLite file."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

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
# The chains and their heads in the two commits `run` makes, OLDER (HEAD~1) and HEAD: HEAD adds a revision to agents and
# a chain OLDER does not have. No id holds a chain's name, so a line that names both was given both.
RUNS, RUN_NOTES = "20261201_0900_runs", "20261210_0900_run_notes"
ITEMS, UPLOADS = "20261202_0900_items", "20261203_0900_uploads"
LAB = "20261206_1100_item_cards"
OLDER = "HEAD~1"
AT_OLDER = {"agents": RUNS, "kb": ITEMS}
AT_HEAD = {"agents": RUN_NOTES, "kb": ITEMS, "files": UPLOADS}
# Runs the script it is given with its real arguments, with the staging database replaced by the SQLite file DB_FILE
# names. It answers only for the proxy's address, and only a read-only session whose waits have a limit: SQLite takes
# neither, so a check that dropped them would pass here and write to, or hang on, the real one. With no DB_FILE the real
# driver connects, to a port nothing listens on.
LAUNCHER = """
import os, runpy, sys
import sqlalchemy.ext.asyncio as aio
from sqlalchemy.engine import make_url

real = aio.create_async_engine


def stand_in(url, connect_args):
    if connect_args.get("server_settings", {}).get("default_transaction_read_only") != "on":
        sys.exit("stand-in: the session may write")
    if not all(0 < connect_args.get(k, 0) <= 30 for k in ("timeout", "command_timeout")):
        sys.exit("stand-in: a connection or a query may wait for ever")
    u = make_url(url)
    asked = (u.drivername, u.host, u.port, u.database)
    expected = ("postgresql+asyncpg", "127.0.0.1", int(os.environ["STG_PROXY_PORT"]), "d")
    if asked != expected:
        sys.exit(f"stand-in: asked {asked}, the proxy is {expected}")
    return real("sqlite+aiosqlite:///" + os.environ["DB_FILE"])


if os.environ.get("DB_FILE"):
    aio.create_async_engine = stand_in
sys.argv = sys.argv[1:]
sys.path[0] = os.path.dirname(sys.argv[0])
runpy.run_path(sys.argv[0], run_name="__main__")
"""
STUBS = {
    # With PROXY_PID set, `fly proxy` stays up as the real one does, and `nc` answers once its pid is written.
    "fly": 'echo "fly $*" >> "$LOG"\n'
    'if [ "$1" = proxy ] && [ -n "${PROXY_PID:-}" ]; then echo $$ > "$PROXY_PID"; exec sleep 300; fi\n'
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
    "nc": '[ "${NC:-}" != down ] || exit 1\n[ -z "${PROXY_PID:-}" ] || [ -s "$PROXY_PID" ]\n',
    # `uv run ... python <script> <args>`: the script runs under this interpreter, through LAUNCHER.
    # With SIGNAL set the deploy script gets it while it waits for the check, which then answers as it would have.
    "uv": 'echo "uv $*" >> "$LOG"\n[ -z "${SIGNAL:-}" ] || kill -s "$SIGNAL" "$PPID"\n'
    'while [ $# -gt 0 ] && [ "$1" != python ]; do shift; done\nshift\n'
    f'exec "{sys.executable}" "$LAUNCHER" "$@"\n',
    # `python3 -c` (the secrets and port checks) runs for real. The two `python3 -` heredocs would call the public
    # origin: the login page check passes, and the signed-in request, the first step after the model key check, fails,
    # so a run ends there and nothing after it is stubbed.
    "python3": f'[ "$1" = - ] || exec "{sys.executable}" "$@"\ncat > /dev/null\n'
    'if [ -n "${STG_EMAIL+set}" ]; then echo "python3 sign-in" >> "$LOG"; exit 1; fi\n',
}


def free_port() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return str(s.getsockname()[1])


def add_revision(repo: Path, chain: str, revision: str, down: str | None = None) -> None:
    versions = repo / f"services/{chain}-service/migrations/versions"
    versions.mkdir(parents=True, exist_ok=True)
    (versions / f"{revision}.py").write_text(
        f"revision = {revision!r}\ndown_revision = {down!r}\nbranch_labels = None\ndepends_on = None\n\n\n"
        "def upgrade():\n    pass\n\n\ndef downgrade():\n    pass\n"
    )


def record(db: Path, recorded: dict[str, str]) -> None:
    """The version table each chain keeps in the shared database, holding the revision given for it."""
    with contextlib.closing(sqlite3.connect(db)) as c, c:
        for chain, revision in recorded.items():
            c.execute(f"CREATE TABLE alembic_version_{chain} (version_num VARCHAR(32) NOT NULL)")
            c.execute(f"INSERT INTO alembic_version_{chain} VALUES (?)", (revision,))  # noqa: S608


def run(
    tmp: Path,
    lab_migration: bool = False,
    recorded: dict[str, str] | None = None,
    db_answers: bool = True,
    head_lists_chains: bool = True,
    **env: str,
) -> tuple[subprocess.CompletedProcess[str], str]:
    """stg_deploy.sh from a repo of two commits (three with `lab_migration`). `recorded` is what the database holds, by
    default every head of the last commit; `db_answers=False` leaves nothing behind the proxy, and
    `head_lists_chains=False` gives the last commit a list of chains with only its comment."""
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
        "rollback_check.py",
    ):
        # Without the check a rollback runs unchecked; the tests then fail on that and not on the copy.
        if name == "rollback_check.py" and not (ROOT / "deploy/fly" / name).exists():
            continue
        shutil.copy(ROOT / "deploy/fly" / name, repo / "deploy/fly" / name)
    # The staging env check reads processes.toml, fly.toml and env.sh from the commit and loads the host from beside it.
    (repo / "deploy/host").mkdir()
    shutil.copy(ROOT / "deploy/host/ops_host.py", repo / "deploy/host/ops_host.py")
    # The model key check is `sh stg_model_keys.sh check`; the stub only logs that it was asked.
    (repo / "deploy/fly/stg_model_keys.sh").write_text('#!/bin/sh\necho "stg_model_keys ${1:-issue}" >> "$LOG"\n')
    chains = repo / "deploy/images/chains"
    chains.parent.mkdir()
    chains.write_text("# The migration chains in the order they run.\nagents\nkb\n")
    add_revision(repo, "agents", RUNS)
    add_revision(repo, "kb", ITEMS)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git[:3], "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "older"], check=True)
    chains.write_text(chains.read_text() + "files\n" if head_lists_chains else "# No chain.\n")
    add_revision(repo, "agents", RUN_NOTES, down=RUNS)
    add_revision(repo, "files", UPLOADS)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "x"], check=True)
    # origin/develop is what the deploy compares migrations with; a lab commit sits one past it.
    subprocess.run([*git, "update-ref", "refs/remotes/origin/develop", "HEAD"], check=True)
    if lab_migration:
        add_revision(repo, "kb", LAB, down=ITEMS)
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
    launcher, db = tmp / "launcher.py", tmp / "staging.db"
    launcher.write_text(LAUNCHER)
    record(db, recorded or {**AT_HEAD, **({"kb": LAB} if lab_migration else {})})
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
            "STG_PROXY_PORT": free_port(),
            "LAUNCHER": str(launcher),
            "DB_FILE": str(db) if db_answers else "",
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return proc, log.read_text()


def rollback(tmp: Path, **more: Any) -> tuple[subprocess.CompletedProcess[str], str]:
    return run(tmp, **{"STG_ROLLBACK": "1", "HEALTH": "up", **more})


def assert_refused_before_the_machine(proc: subprocess.CompletedProcess[str], calls: str) -> None:
    assert proc.returncode != 0, f"the rollback was not refused:\n{proc.stdout}{proc.stderr}{calls}"
    # deploy-staging.yml reads the line as "the machine changed", so a refusal must not print it either.
    assert "fly machine" not in calls and "replacing the machine" not in proc.stdout, proc.stdout + calls


def line_naming(text: str, *words: str) -> bool:
    return any(all(w in line for w in words) for line in text.splitlines())


def test_rollback_swaps_the_image_and_checks_the_database_and_health_only(tmp_path: Path) -> None:
    proc, calls = rollback(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "rollback_check.py" in calls, f"the rollback never asked the database:\n{calls}"
    assert calls.index("rollback_check.py") < calls.index("fly machine"), calls
    assert "--build-only" not in calls
    assert "ssh console" in calls
    assert "fly deploy" not in calls, "a rollback ran the release command through fly deploy"
    for m in ("m1", "m2"):
        assert f"fly machine update {m} -a stg-app --image registry.fly.io/stg-app:" in calls, calls
    for step in ("docker run", "make -s", "psql"):
        assert step not in calls, f"a rollback ran {step}:\n{calls}"
    assert "OCR" not in proc.stdout and "walk" not in proc.stdout


@pytest.mark.parametrize(
    ("ref", "recorded", "needs"),
    [(OLDER, AT_HEAD, RUNS), ("HEAD", {**AT_HEAD, "agents": RUNS}, RUN_NOTES)],
    ids=["database-ahead", "database-behind"],
)
def test_a_rollback_to_an_image_that_cannot_start_on_the_database_is_refused_before_the_machine_is_touched(
    tmp_path: Path, ref: str, recorded: dict[str, str], needs: str
) -> None:
    """Fails when the machine gets an image whose service then refuses to start, or when the refusal does not name the
    chain and the revision that image needs."""
    proc, calls = rollback(tmp_path, REF=ref, recorded=recorded)
    assert_refused_before_the_machine(proc, calls)
    assert line_naming(proc.stderr, "agents", needs), proc.stderr


def test_a_chain_the_older_image_does_not_have_does_not_refuse_the_rollback(tmp_path: Path) -> None:
    """Fails when every chain the database records is judged (or HEAD's list of chains is read in place of REF's): files
    was added after REF, no service of that image reads it, and the rollback is safe."""
    proc, calls = rollback(tmp_path, REF=OLDER, recorded={**AT_OLDER, "files": UPLOADS})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "rollback_check.py" in calls, f"the rollback never asked the database:\n{calls}"
    assert "fly machine update m1" in calls, calls


@pytest.mark.parametrize(
    "broken",
    [{"NC": "down"}, {"db_answers": False}, {"head_lists_chains": False}],
    ids=["proxy-exits", "nothing-behind-the-proxy", "no-chain-listed"],
)
def test_a_rollback_that_cannot_ask_the_database_is_refused_and_names_the_way_past(
    tmp_path: Path, broken: dict[str, Any]
) -> None:
    """Fails when no answer, or no chain to ask about, reads as a good one, or when the refusal leaves a person with
    staging down and no way on: the switch that skips the check, and the restore that makes skipping it right."""
    proc, calls = rollback(tmp_path, **broken)
    assert_refused_before_the_machine(proc, calls)
    assert "STG_ROLLBACK_UNCHECKED=1" in proc.stderr and "stg-db-restore" in proc.stderr, proc.stderr


@pytest.mark.parametrize(
    ("recorded", "starts"),
    [(AT_OLDER, True), ({**AT_OLDER, "agents": RUN_NOTES}, False)],
    ids=["may-start", "may-not-start"],
)
def test_a_dry_rollback_prints_what_it_compared_per_chain_and_changes_nothing(
    tmp_path: Path, recorded: dict[str, str], starts: bool
) -> None:
    """Fails when DRY=1 goes on to swap the machine, answers 0 for an image that cannot start, or leaves out a chain or
    either of its two revisions."""
    proc, calls = rollback(tmp_path, REF=OLDER, recorded=recorded, DRY="1")
    for step in ("fly machine", "fly deploy", "psql", "docker"):
        assert step not in calls, f"a dry rollback ran {step}:\n{calls}"
    assert (proc.returncode == 0) is starts, proc.stdout + proc.stderr
    for chain, needs in AT_OLDER.items():
        assert line_naming(proc.stdout, chain, recorded[chain], needs), f"{chain}:\n{proc.stdout}{proc.stderr}"


def test_dry_on_a_plain_deploy_is_refused_before_it_calls_fly(tmp_path: Path) -> None:
    """Fails when a deploy ignores DRY=1 and so builds and replaces the machine for someone who asked to only look."""
    proc, calls = run(tmp_path, DRY="1")
    assert "fly" not in calls, calls
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "DRY" in proc.stderr, proc.stderr


def test_dry_on_an_unchecked_rollback_is_refused_before_it_calls_fly(tmp_path: Path) -> None:
    """Fails when DRY=1 with the check left out ends well: nothing was compared, and exit 0 reads as "may start"."""
    proc, calls = rollback(tmp_path, STG_ROLLBACK_UNCHECKED="1", DRY="1")
    assert "fly" not in calls, calls
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "DRY" in proc.stderr and "STG_ROLLBACK_UNCHECKED=1" in proc.stderr, proc.stderr


@pytest.mark.parametrize("signal_name", ["TERM", "HUP"])
def test_a_rollback_told_to_stop_during_the_check_stops_and_closes_the_proxy(tmp_path: Path, signal_name: str) -> None:
    """Fails when the script cleans up and then goes on to replace the machine, or dies with the proxy left open."""
    pid_file = tmp_path / "proxy.pid"
    proc, calls = rollback(tmp_path, SIGNAL=signal_name, PROXY_PID=str(pid_file))
    pid = int(pid_file.read_text())
    try:
        assert "fly machine" not in calls, calls
        assert proc.returncode == 130, proc.stdout + proc.stderr
        assert gone(pid), "fly proxy still runs"
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def gone(pid: int) -> bool:
    """Whether the process ends within five seconds; one that ended and was not yet reaped (Z) counts as ended."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        ps = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False)
        if ps.stdout.strip()[:1] in ("", "Z"):
            return True
        time.sleep(0.05)
    return False


def test_the_proxy_to_the_database_is_closed_after_a_refused_and_a_finished_rollback(tmp_path: Path) -> None:
    """Fails when a way out leaves `fly proxy` running: a superuser's path to the database stays open, and the next run
    finds its port taken."""
    for name, ref, passes in (("refused", OLDER, False), ("finished", "HEAD", True)):
        pid_file = tmp_path / f"{name}.pid"
        (tmp_path / name).mkdir()
        proc, calls = rollback(tmp_path / name, REF=ref, PROXY_PID=str(pid_file))
        assert pid_file.exists(), f"{name}: the rollback never opened the proxy:\n{calls}"
        pid = int(pid_file.read_text())
        try:
            assert gone(pid), f"{name}: fly proxy still runs"
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        assert (proc.returncode == 0) is passes, f"{name}: {proc.stdout}{proc.stderr}"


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
    # The database is at the lab's head, so the image starts; only a deploy is refused over migrations develop lacks.
    proc, _ = rollback(tmp_path, lab_migration=True)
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
