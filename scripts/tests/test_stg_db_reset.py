"""deploy/fly/stg_db_reset.sh and stg_db_restore.sh with every outside tool replaced by a stub that logs its command.
Failure modes: a reset or restore aimed at an app other than the one staging.env names; a run without CONFIRM=staging; a
drop that runs before the plan is printed, before the snapshot, or while the machines still hold connections; a reset
that deploys something other than origin/develop or leaves the roles teams' stale ids; a snapshot directory that grows
without bound; and what the reset must leave behind so the next deploy passes: the account's model provider key saved
again, and the STAGING_ROLES_ENV secret holding the roles file the deploy just wrote; and a run that goes on after a
guard should have stopped it: a database URL from the environment, a PG variable that sends psql to another server, or
a URL file that names none, taking the drop to another database; a machine that will not stop, cannot be listed or is
not there before the drop; an unreadable pin file, or a dangling link, read as no pin; an empty snapshot restored after
the drop; a failed restore that leaves the machines stopped without saying so; a proxy that exits, never answers or is
another process's port; and a deploy with no team ids replacing the roles secret; and the model keys the drop took: the
deploy's key check left on (it stops the deploy before the role seed) or left off past that one call, keys not issued
and checked before the provider key is saved, and a smoke check that runs after they failed; and a DRY=1 that
neither script knows, which would drop the schema for someone who asked to only look, or stop at the deploy after it;
and a reset that ends green while the court order demo it dropped was not set up again.
Nothing here reaches Fly, GitHub or a database."""

from __future__ import annotations

import contextlib
import importlib.util
import itertools
import json
import os
import re
import shutil
import socket
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
STUBS = {
    "fly": 'echo "fly $*" >> "$LOG"\n[ "$1 $2" != "machine list" ] || printf "m1\\nm2\\n"\n',
    "docker": 'echo "docker $*" >> "$LOG"\ncase "$*" in *pg_dump*) echo DUMP ;; esac',
    "psql": 'echo "psql $*" >> "$LOG"\n'
    'for a in "$@"; do case "$a" in *.sql) tr "\\n" " " < "$a" >> "$LOG"; echo >> "$LOG"; tr "\\n" " " < "$a";; '
    'esac; done\ncase "$*" in *relname*) echo agents_runs ;; esac\n',
    "nc": "exit 0\n",
    # The reset starts the demo's setup with uv; STUB_SETUP_FAILS=1 makes that setup end with 3 failed steps.
    "uv": 'echo "uv $*" >> "$LOG"\n[ -z "${STUB_SETUP_FAILS:-}" ] || exit 3\n',
    # `gh secret set` reads the value on stdin; GH_FAIL=1 refuses it the way a missing login or repo right does.
    "gh": 'echo "gh $*" >> "$LOG"\ncase "$*" in *"secret set"*) cat > "$GH_STDIN" ;; esac\n'
    '[ -z "${GH_FAIL:-}" ] || { echo "gh: HTTP 403: Resource not accessible" >&2; exit 1; }\n',
}
# What a staging deploy does that the reset depends on. Opt-in through the environment, so the default run is the
# plain stub: STUB_SEED writes the roles ids the real seed appends to staging-roles.env; STUB_NEEDS_KEY fails a smoke
# check that runs before the model key was saved (the chat turn has no model); STUB_DEPLOY_FAILS and STUB_SMOKE_FAILS
# make the deploy, or the separate smoke check, exit non-zero after the seed.
KEY_CALL = "install_api.py secret"
# Each stub ends its log line with KEYSKIP=<STG_SKIP_MODEL_KEY_CHECK as that step sees it>, so a test reads which
# steps the switch reached. STUB_KEYS_FAIL=issue or check makes that mode of stg_model_keys.sh exit 4.
DEPLOY_STUB = (
    'echo "stg_deploy REF=$REF GEN=${STG_SEED_GENERATE:-} ALLOW=${STG_ALLOW_NEW_MIGRATIONS:-} '
    'SKIP_SMOKE=${SKIP_SMOKE:-} KEYSKIP=${STG_SKIP_MODEL_KEY_CHECK:-}" >> "$LOG"\n'
    '[ -z "${STUB_SEED:-}" ] || printf "STG_ROLES_TEAM=team_new\\nSTG_ROLES_TEAM_2=team_new2\\n" '
    '>> "$OPS_STAGING_CONFIG/staging-roles.env"\n'
    'if [ -n "${STUB_NEEDS_KEY:-}" ] && [ "${SKIP_WALK:-0}" != 1 ] && [ "${SKIP_SMOKE:-0}" != 1 ] \\\n'
    f"  && ! grep -q '{KEY_CALL}' \"$LOG\"; then echo 'smoke: the chat turn has no model' >&2; exit 1; fi\n"
    '[ -z "${STUB_DEPLOY_FAILS:-}" ] || exit 7\n'
)
KEYS_STUB = (
    'echo "stg_model_keys ${1:-issue} KEYSKIP=${STG_SKIP_MODEL_KEY_CHECK:-}" >> "$LOG"\n'
    '[ "${STUB_KEYS_FAIL:-}" != "${1:-issue}" ] || exit 4\n'
)
SMOKE_STUB = (
    'echo "stg_smoke KEYSKIP=${STG_SKIP_MODEL_KEY_CHECK:-}" >> "$LOG"\n'
    f'if [ -n "${{STUB_NEEDS_KEY:-}}" ] && ! grep -q \'{KEY_CALL}\' "$LOG"; then '
    "echo 'smoke: the chat turn has no model' >&2; exit 1; fi\n"
    '[ -z "${STUB_SMOKE_FAILS:-}" ] || exit 9\n'
)
SNAP_ID = "20261201T000000Z"
LOCAL_KEY = "sk-from-the-owners-shell"
ADMIN_PASSWORD = "first-admin-local-pw"
ROLE_PASSWORD = "pw-roles-1"


def setup(tmp: Path, pin: str = "") -> tuple[Path, Path, dict[str, str]]:
    repo = tmp / "repo"
    (repo / "deploy/fly").mkdir(parents=True)
    (repo / "deploy/images").mkdir(parents=True)
    # Every script beside the reset, so a helper it calls resolves; the deploy, the model keys and the smoke check are
    # stubs, written after the copy so they replace the real ones.
    for src in [*sorted((ROOT / "deploy/fly").glob("*.sh")), *sorted((ROOT / "deploy/fly").glob("*.py"))]:
        shutil.copy(src, repo / "deploy/fly" / src.name)
    (repo / "deploy/fly/stg_deploy.sh").write_text("#!/bin/sh\n" + DEPLOY_STUB)
    (repo / "deploy/fly/stg_model_keys.sh").write_text("#!/bin/sh\n" + KEYS_STUB)
    (repo / "deploy/fly/stg_smoke.sh").write_text("#!/bin/sh\n" + SMOKE_STUB)
    (repo / "deploy/images/chains").write_text("# chains\nagents\nkb\nplatform\n")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git[:3], "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "x"], check=True)
    subprocess.run([*git, "update-ref", "refs/remotes/origin/develop", "HEAD"], check=True)
    bin_dir, conf = tmp / "bin", tmp / "conf"
    bin_dir.mkdir()
    conf.mkdir()
    for name, body in STUBS.items():
        (bin_dir / name).write_text("#!/bin/sh\n" + body)
        (bin_dir / name).chmod(0o755)
    (conf / "staging.env").write_text("STG_APP=stg-app\nSTG_DB_APP=stg-db\nSTG_APP_PREFIX=stg-\n")
    (conf / "staging-db-url.txt").write_text("postgresql://u:p@h:5432/opsdb?sslmode=disable\n")
    (conf / "staging-roles.env").write_text(
        "STG_ROLES_TEAM=team_old\nSTG_ROLES_TEAM_2=team_old2\n"
        f"STG_ROLE_ADMIN_EMAIL=a@x\nSTG_ROLE_ADMIN_PASSWORD={ROLE_PASSWORD}\n"
    )
    (conf / "staging-admin.env").write_text(
        f"OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD={ADMIN_PASSWORD}\n"
    )
    if pin:
        (conf / "staging-pin").write_text(pin)
    log = tmp / "calls.log"
    log.touch()
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp),
        "OPS_STAGING_CONFIG": str(conf),
        "LOG": str(log),
        "GH_STDIN": str(tmp / "gh-stdin"),
        # The script refuses a proxy port something already answers on; a free one keeps a run from depending on the
        # machine's own 15433.
        "STG_PROXY_PORT": free_port(),
    }
    return repo, conf, env


def free_port() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return str(s.getsockname()[1])


def run(
    tmp: Path,
    script: str = "stg_db_reset.sh",
    pin: str = "",
    snapshot: str | None = None,
    edit_conf: Callable[[Path], None] | None = None,
    **env: str,
) -> tuple[subprocess.CompletedProcess[str], str, Path]:
    repo, conf, base = setup(tmp, pin)
    if edit_conf:
        edit_conf(conf)
    if snapshot is not None:
        (conf / "staging-snapshots").mkdir()
        (conf / "staging-snapshots" / f"{SNAP_ID}.dump").write_text(snapshot)
    proc = subprocess.run(
        ["sh", str(repo / "deploy/fly" / script)],
        env={**base, **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    return proc, (tmp / "calls.log").read_text(), conf


def test_a_reset_of_an_app_other_than_the_configured_one_is_refused(tmp_path: Path) -> None:
    # The prefix check lets any app named like staging through; only the file's own name is staging.
    proc, calls, _ = run(tmp_path, CONFIRM="staging", STG_APP="stg-prod")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert calls == "", calls


def test_a_reset_without_confirm_staging_is_refused(tmp_path: Path) -> None:
    for confirm in ({}, {"CONFIRM": "yes"}):
        proc, calls, _ = run(tmp_path / (confirm.get("CONFIRM") or "none"), **confirm)
        assert proc.returncode == 2, proc.stdout + proc.stderr
        assert "CONFIRM=staging" in proc.stderr
        assert calls == "", calls


def test_a_reset_pinned_to_a_release_pr_is_refused_before_anything_is_dropped(tmp_path: Path) -> None:
    proc, calls, _ = run(tmp_path, pin="deadbeef", CONFIRM="staging")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "psql" not in calls and "machine stop" not in calls, calls


def test_the_plan_is_printed_then_snapshot_stop_drop_and_a_develop_deploy_follow_in_order(tmp_path: Path) -> None:
    proc, calls, conf = run(tmp_path, CONFIRM="staging")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = proc.stdout
    assert out.index("will drop") < out.index("DROP SCHEMA public CASCADE"), out
    assert "agents_runs" in out and "opsdb" in out and "stg-app" in out
    order = [
        calls.index(s)
        for s in ("pg_dump", "fly machine stop m1", "DROP SCHEMA public CASCADE", "stg_deploy REF=origin/develop")
    ]
    assert order == sorted(order), calls
    assert "fly machine stop m2" in calls
    assert "GEN=1" in calls and "ALLOW=" in calls and "ALLOW=1" not in calls
    assert len(list((conf / "staging-snapshots").glob("*.dump"))) == 1


def test_the_roles_teams_ids_are_dropped_with_the_database_and_the_file_is_kept_aside(tmp_path: Path) -> None:
    proc, _, conf = run(tmp_path, CONFIRM="staging")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    left = (conf / "staging-roles.env").read_text()
    assert "STG_ROLES_TEAM" not in left and "STG_ROLE_ADMIN_EMAIL=a@x" in left, left
    assert "team_old" in (conf / "staging-roles.env.before-reset").read_text()


def test_only_the_last_three_snapshots_are_kept(tmp_path: Path) -> None:
    repo, conf, env = setup(tmp_path)
    snaps = conf / "staging-snapshots"
    snaps.mkdir()
    for day in range(1, 6):
        (snaps / f"2026120{day}T000000Z.dump").write_text("old")
    proc = subprocess.run(
        ["sh", str(repo / "deploy/fly/stg_db_reset.sh")],
        env={**env, "CONFIRM": "staging"},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    kept = sorted(p.name for p in snaps.glob("*.dump"))
    assert len(kept) == 3, kept
    assert not {"20261201T000000Z.dump", "20261202T000000Z.dump", "20261203T000000Z.dump"} & set(kept), kept
    assert kept[-1] > "20261205T000000Z.dump", kept  # the new snapshot is the newest


def test_a_restore_of_an_app_other_than_the_configured_one_is_refused(tmp_path: Path) -> None:
    proc, calls, _ = run(tmp_path, "stg_db_restore.sh", CONFIRM="staging", SNAP=SNAP_ID, STG_APP="stg-prod")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert calls == "", calls


def test_a_restore_without_confirm_or_with_an_unknown_snapshot_is_refused(tmp_path: Path) -> None:
    proc, calls, _ = run(tmp_path / "a", "stg_db_restore.sh", SNAP=SNAP_ID)
    assert proc.returncode == 2 and "CONFIRM=staging" in proc.stderr and calls == "", proc.stderr
    proc, calls, _ = run(tmp_path / "b", "stg_db_restore.sh", CONFIRM="staging", SNAP="../../etc/passwd")
    assert proc.returncode == 2 and calls == "", proc.stderr
    proc, calls, _ = run(tmp_path / "c", "stg_db_restore.sh", CONFIRM="staging", SNAP=SNAP_ID)
    assert proc.returncode == 2 and "no snapshot" in proc.stderr and calls == "", proc.stderr


def test_a_restore_stops_the_machines_drops_the_schema_then_restores_the_dump(tmp_path: Path) -> None:
    repo, conf, env = setup(tmp_path)
    (conf / "staging-snapshots").mkdir()
    (conf / "staging-snapshots" / f"{SNAP_ID}.dump").write_text("DUMP")
    proc = subprocess.run(
        ["sh", str(repo / "deploy/fly/stg_db_restore.sh")],
        env={**env, "CONFIRM": "staging", "SNAP": SNAP_ID},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    calls = (tmp_path / "calls.log").read_text()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    order = [
        calls.index(s)
        for s in ("fly machine stop m1", "DROP SCHEMA public CASCADE", "pg_restore", "fly machine start m1")
    ]
    assert order == sorted(order), calls


# Guards that end a run with an exit code and a message. Each row is a place the run must stop: at a database the
# environment named or the URL file does not name, at an empty dump, at a machine that will not stop, be listed or be
# found, at a failed restore that leaves the machines stopped, at a pin file that cannot be read, at a proxy that is
# missing or not fly's, and at a roles secret a deploy with no team ids would overwrite. `never` is what the stubs must
# not have been asked: the dump, the stop, the drop (the psql stub logs the file it was given) and the restore; a row
# names its own list where the run legitimately goes further. A row runs once for each script and each config edit it
# lists.
RESET, RESTORE = "stg_db_reset.sh", "stg_db_restore.sh"
BOTH = (RESET, RESTORE)
AT_SNAP = {"CONFIRM": "staging", "SNAP": SNAP_ID}  # the reset reads CONFIRM and ignores SNAP
UNTOUCHED = ("pg_dump", "machine stop", "psql", "DROP SCHEMA", "pg_restore")
REAL_SLEEP = shutil.which("sleep") or "/bin/sleep"
FLY_LOGS = 'echo "fly $*" >> "$LOG"\n'
FLY_LISTS = '[ "$1 $2" != "machine list" ] || printf "m1\\nm2\\n"\n'
KEYS_MESSAGE = "the model keys were not issued or models-service does not accept them"


def unchanged(conf: Path) -> None:
    pass


def db_url_file(text: str | None) -> Callable[[Path], None]:
    """The staging-db-url.txt the script reads: `text` as its contents, or no file for None."""

    def edit(conf: Path) -> None:
        target = conf / "staging-db-url.txt"
        if text is None:
            target.unlink()
        else:
            target.write_text(text)

    return edit


def unreadable_pin(conf: Path) -> None:
    # A directory fails `cat` for every user; a file with mode 0 still reads as root.
    (conf / "staging-pin").mkdir()


def dangling_pin(conf: Path) -> None:
    # `[ -e ]` follows the link and says no, which reads as no pin; the link is the only sign a pin may be there.
    (conf / "staging-pin").symlink_to(conf / "no-such-pin")


@dataclass(frozen=True)
class Guard:
    scripts: tuple[str, ...]
    env: dict[str, str]
    code: int
    says: tuple[str, ...]  # in stderr
    never: tuple[str, ...] = UNTOUCHED  # in the log of commands the stubs were run with
    stubs: dict[str, str] = field(default_factory=dict)
    snapshot: str | None = None  # the contents of the snapshot SNAP names, when the script reads one
    holds_port: bool = False  # another process listens on the proxy's port
    conf_edits: dict[str, Callable[[Path], None]] = field(default_factory=lambda: {"": unchanged})


def pg_variable(name: str, value: str) -> Any:
    """A run with one PG variable set, which psql would read: refused before the proxy, the dump or any statement."""
    return pytest.param(
        Guard(BOTH, {**AT_SNAP, name: value}, 2, (f"{name} is set",), (*UNTOUCHED, "fly proxy"), snapshot="DUMP"),
        id=f"pg-variable-{name}",
    )


GUARDS = [
    pytest.param(
        Guard(
            (RESET,),
            {"CONFIRM": "staging", "STG_DB_DIRECT_URL": "postgresql://x@prod-db:5432/prod"},
            2,
            ("STG_DB_DIRECT_URL",),
        ),
        id="database-url-from-the-environment",
    ),
    # One row per way of reaching a server the URL file does not name: another address for the host the URL names, a
    # whole connection read from a service file, and a variable that is set but empty (the check is "set", not
    # "non-empty").
    pg_variable("PGHOSTADDR", "127.0.0.2"),
    pg_variable("PGSERVICE", "x"),
    pg_variable("PGHOST", ""),
    pytest.param(
        Guard(
            BOTH,
            AT_SNAP,
            2,
            ("staging-db-url.txt",),
            (*UNTOUCHED, "fly proxy"),
            snapshot="DUMP",
            conf_edits={
                "missing": db_url_file(None),
                "empty": db_url_file(""),
                "not a url": db_url_file("not a url\n"),
                "no database name": db_url_file("postgresql://u:p@h:5432/\n"),
            },
        ),
        id="database-url-file-unusable",
    ),
    pytest.param(
        Guard(BOTH, {**AT_SNAP, "DRY": "1"}, 2, ("DRY",), (*UNTOUCHED, "fly proxy", "stg_deploy"), snapshot="DUMP"),
        id="dry-run-asked",
    ),
    pytest.param(Guard((RESTORE,), AT_SNAP, 2, ("empty",), snapshot=""), id="empty-snapshot"),
    pytest.param(
        Guard(
            BOTH,
            AT_SNAP,
            1,
            ("did not stop",),
            never=("DROP SCHEMA", "pg_restore"),  # the stop was asked and refused; the drop must not follow
            stubs={"fly": FLY_LOGS + FLY_LISTS + '[ "$1 $2 $3" != "machine stop m2" ] || exit 1\n'},
            snapshot="DUMP",
        ),
        id="machine-will-not-stop",
    ),
    pytest.param(
        Guard(
            BOTH,
            AT_SNAP,
            1,
            ("could not list",),
            never=("DROP SCHEMA", "pg_restore", "machine stop"),
            stubs={"fly": FLY_LOGS + '[ "$1 $2" != "machine list" ] || exit 1\n'},
            snapshot="DUMP",
        ),
        id="machine-list-fails",
    ),
    pytest.param(
        Guard(
            BOTH,
            AT_SNAP,
            1,
            ("lists no machines",),
            never=("DROP SCHEMA", "pg_restore", "machine stop"),
            stubs={"fly": FLY_LOGS},  # `machine list` succeeds and prints no id, so no machine would be stopped
            snapshot="DUMP",
        ),
        id="machine-list-empty",
    ),
    pytest.param(
        Guard(
            (RESTORE,),
            AT_SNAP,
            1,
            ("pg_restore of snapshot", "machines are stopped", "fly machine start"),
            never=("fly machine start",),  # the log: nothing starts them onto a half-restored schema
            stubs={"docker": 'echo "docker $*" >> "$LOG"\ncase "$*" in *pg_restore*) exit 1 ;; esac'},
            snapshot="DUMP",
        ),
        id="failed-pg_restore",
    ),
    pytest.param(
        Guard(
            (RESET,),
            {"CONFIRM": "staging"},
            2,
            ("cannot be read",),
            conf_edits={"pin is not a readable file": unreadable_pin, "pin is a dangling link": dangling_pin},
        ),
        id="pin-file-unreadable",
    ),
    pytest.param(
        Guard(
            (RESET,),
            {"CONFIRM": "staging"},
            1,
            ("exited (3)",),
            stubs={"fly": FLY_LOGS + '[ "$1" != proxy ] || exit 3\n' + FLY_LISTS, "nc": "exit 1\n"},
        ),
        id="proxy-exits",
    ),
    pytest.param(
        Guard(
            (RESET,),
            {"CONFIRM": "staging"},
            1,
            ("never answered",),
            # A proxy that stays up and never opens its port; the clock is faked so the 30 waits take no time.
            stubs={
                "fly": FLY_LOGS + f'[ "$1" != proxy ] || exec {REAL_SLEEP} 40\n' + FLY_LISTS,
                "nc": "exit 1\n",
                "sleep": "exit 0\n",
            },
        ),
        id="proxy-never-answers",
    ),
    pytest.param(
        Guard(
            (RESET,),
            {"CONFIRM": "staging"},
            1,
            ("already answers",),
            (*UNTOUCHED, "fly proxy"),
            holds_port=True,
        ),
        id="port-held-by-another-process",
    ),
    pytest.param(
        Guard(
            (RESET,),
            # The deploy stops before the role seed, so staging-roles.env has no team ids; the exit status is the
            # deploy stub's own (7), and the secret keeps the ids it had.
            {"CONFIRM": "staging", "STUB_DEPLOY_FAILS": "1"},
            7,
            ("no STG_ROLES_TEAM lines",),
            never=("gh secret",),
        ),
        id="roles-secret-kept-when-the-deploy-made-no-teams",
    ),
    # The key step failing, in each of its two commands: the exit status is that command's (4), and the smoke check,
    # whose chat turn would call models-service with keys it does not accept, never runs.
    *[
        pytest.param(
            Guard((RESET,), {"CONFIRM": "staging", "STUB_KEYS_FAIL": mode}, 4, (KEYS_MESSAGE,), never=("stg_smoke",)),
            id=f"model-keys-{mode}-fails",
        )
        for mode in ("issue", "check")
    ],
]


@pytest.mark.parametrize("guard", GUARDS)
def test_a_refused_or_failed_run_exits_with_its_code_and_message_and_reaches_no_later_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, guard: Guard
) -> None:
    for name, body in guard.stubs.items():
        monkeypatch.setitem(STUBS, name, body)
    with contextlib.ExitStack() as stack:
        env = dict(guard.env)
        if guard.holds_port:
            # Listening is enough: a connect succeeds whether or not anything accepts.
            held = stack.enter_context(socket.socket())
            held.bind(("127.0.0.1", 0))
            held.listen()
            env["STG_PROXY_PORT"] = str(held.getsockname()[1])
        for n, (script, (label, edit)) in enumerate(itertools.product(guard.scripts, guard.conf_edits.items())):
            where = f"{script} {label}".strip()
            proc, calls, _ = run(tmp_path / f"run-{n}", script, snapshot=guard.snapshot, edit_conf=edit, **env)
            assert proc.returncode == guard.code, f"{where}: {proc.stdout + proc.stderr}"
            for said in guard.says:
                assert said in proc.stderr, f"{where}: {proc.stderr}"
            for command in guard.never:
                assert command not in calls, f"{where}: {calls}"


# What the reset leaves behind so that the next deploy passes. The key is saved on the machine by deploy/install/
# install_api.py secret (the one script that signs in as the first admin and saves the account's provider key), run
# through `fly ssh console`, so the key and the admin's password are read from the machine's own environment and never
# reach this computer. The name is the account's provider key the smoke chat turn and the PDF read call through.
KEY_NAME = "OPENAI_API_KEY"


def lines_with(calls: str, *needles: str) -> list[int]:
    return [i for i, line in enumerate(calls.splitlines()) if all(n in line for n in needles)]


def test_the_model_key_is_saved_on_the_machine_before_the_reset_runs_its_smoke_check(tmp_path: Path) -> None:
    # Dropping the schema drops the account's saved provider key, so a smoke check that runs first has no model for its
    # chat turn and the PDF read. The deploy's own smoke is held back, the key saved, then the smoke check run alone.
    proc, calls, _ = run(tmp_path, CONFIRM="staging", STUB_NEEDS_KEY="1", OPENAI_API_KEY=LOCAL_KEY)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    deploy, key, smoke = (
        lines_with(calls, *n) for n in (("stg_deploy REF=origin/develop",), ("ssh console", KEY_CALL), ("stg_smoke",))
    )
    assert len(deploy) == 1 and len(key) == 1 and len(smoke) == 1, calls
    assert deploy[0] < key[0] < smoke[0], calls
    line = calls.splitlines()[key[0]]
    assert "-a stg-app" in line, line
    assert re.search(rf"OPS_INSTALL_SECRET_NAME=[\"']?{KEY_NAME}\b", line), line
    # Read by the machine's shell from its own secret, not by this one: the owner's shell holds another key.
    assert re.search(rf"OPS_INSTALL_SECRET_VALUE=[\"']?\$\{{?{KEY_NAME}\b", line), line
    assert re.search(r"OPS_INSTALL_ADMIN_PASSWORD=[\"']?\$", line), line
    assert LOCAL_KEY not in calls + out and ADMIN_PASSWORD not in calls + out


@pytest.mark.parametrize("caller", [None, "0"], ids=["caller-unset", "caller-0"])
def test_the_deploy_alone_skips_the_key_check_then_the_keys_are_issued_and_checked_before_the_key_is_saved(
    tmp_path: Path, caller: str | None
) -> None:
    # The drop took every key's hash, so the deploy's own check would stop it before the role seed: that one call skips
    # the check (STG_SKIP_MODEL_KEY_CHECK=1, whatever the caller had). The keys are then issued and checked, the
    # provider key saved, and the smoke check run last. A skip that reached those steps would be a check turned off.
    proc, calls, _ = run(
        tmp_path, CONFIRM="staging", **({} if caller is None else {"STG_SKIP_MODEL_KEY_CHECK": caller})
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    steps = [
        lines_with(calls, *n)
        for n in (
            ("stg_deploy REF=origin/develop",),
            ("stg_model_keys issue",),
            ("stg_model_keys check",),
            ("ssh console", KEY_CALL),
            ("stg_smoke",),
        )
    ]
    assert all(len(s) == 1 for s in steps), calls
    order = [s[0] for s in steps]
    assert order == sorted(order), calls
    lines = calls.splitlines()
    assert lines[order[0]].endswith(" KEYSKIP=1"), lines[order[0]]
    for later in (order[1], order[2], order[4]):
        assert not lines[later].endswith(" KEYSKIP=1"), lines[later]


def test_the_roles_secret_is_replaced_with_the_file_the_deploy_just_wrote_and_no_value_is_printed(
    tmp_path: Path,
) -> None:
    # The CI deploy reads STAGING_ROLES_ENV; it kept the teams of the dropped database and every role seed answered 403.
    proc, calls, conf = run(tmp_path, CONFIRM="staging", STUB_SEED="1")
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    sets = [ln for ln in calls.splitlines() if ln.startswith("gh ") and "secret set" in ln]
    assert len(sets) == 1, calls
    assert "STAGING_ROLES_ENV" in sets[0] and re.search(r"--env[ =]staging\b", sets[0]), sets[0]
    sent = (tmp_path / "gh-stdin").read_text()
    assert sent == (conf / "staging-roles.env").read_text(), sent
    assert "STG_ROLES_TEAM=team_new" in sent and "STG_ROLES_TEAM_2=team_new2" in sent and "team_old" not in sent
    # Never on a command line or in the log a person reads.
    assert ROLE_PASSWORD not in calls + out and "a@x" not in calls + out


def test_a_refused_secret_update_fails_the_reset_and_prints_the_one_command_that_finishes_it(tmp_path: Path) -> None:
    proc, _, _ = run(tmp_path, CONFIRM="staging", STUB_SEED="1", GH_FAIL="1")
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0, out
    assert re.search(r"gh secret set STAGING_ROLES_ENV --env staging\b.*staging-roles\.env", out), out
    assert ROLE_PASSWORD not in out and "a@x" not in out


@pytest.mark.parametrize("failing", ["deploy", "smoke"])
def test_a_red_deploy_or_smoke_check_still_saves_the_key_and_updates_the_secret(tmp_path: Path, failing: str) -> None:
    # The database is already dropped when either fails, and the next deploy needs the key and the new ids whatever this
    # run's verdict was. The reset still ends red.
    proc, calls, _ = run(tmp_path, CONFIRM="staging", STUB_SEED="1", **{f"STUB_{failing.upper()}_FAILS": "1"})
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert lines_with(calls, "ssh console", KEY_CALL), calls
    assert "STG_ROLES_TEAM=team_new" in (tmp_path / "gh-stdin").read_text(), calls


@pytest.mark.parametrize("fails", [False, True], ids=["setup-green", "setup-red"])
def test_the_reset_sets_the_court_order_demo_up_again_and_is_red_when_that_fails(tmp_path: Path, fails: bool) -> None:
    # The drop took the demo's team, workflows, mailbox and bank tools. A setup that failed is the reset's failure, with
    # the command that runs it again, and the roles secret after it is still replaced.
    proc, calls, _ = run(tmp_path, CONFIRM="staging", STUB_SEED="1", **({"STUB_SETUP_FAILS": "1"} if fails else {}))
    out = proc.stdout + proc.stderr
    setups = lines_with(calls, "uv run", "mailbox_demo.py setup", "--env staging")
    assert len(setups) == 1, f"the demo's setup did not run once: {calls}"
    [deploy], [key] = lines_with(calls, "stg_deploy REF=origin/develop"), lines_with(calls, "ssh console", KEY_CALL)
    assert deploy < key < setups[0], calls
    assert (proc.returncode != 0) == fails, out
    assert ("make court-order-demo ENV=staging SETUP_ONLY=1" in out) == fails, out
    assert "STG_ROLES_TEAM=team_new" in (tmp_path / "gh-stdin").read_text(), calls


class ModelsInstall:
    """platform-service and models-service as one stub. The first admin belongs to several teams (the roles teams the
    seed made), so sign-in names no current team: teamId is null and teamIds lists them, as stg_deploy.sh reads it."""

    TEAMS = ("team_a", "team_b")

    def __init__(self) -> None:
        self.saved: list[tuple[str, str, str | None]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def send(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                principal = {"teamId": None, "teamIds": list(owner.TEAMS)}
                self.send(200, {"data": {"token": "tok", "principal": principal}})

            def do_PUT(self) -> None:
                sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                team = self.headers.get("X-Team-Id")
                if self.headers.get("Authorization") != "Bearer tok" or team not in owner.TEAMS:
                    return self.send(403, {"error": {"code": "team_forbidden"}})
                owner.saved.append((self.path, sent["value"], team))
                return self.send(200, {"data": {"version": 1}})

            def log_message(self, *_: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"


def test_the_key_is_saved_for_a_first_admin_who_belongs_to_several_teams(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # install_api.py reads /app/deploy/images/chains when it loads, a path only the image has.
    real = Path.read_text

    def read_text(path: Path, *args: Any, **kwargs: Any) -> str:
        return "agents\n" if str(path) == "/app/deploy/images/chains" else real(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Path, "read_text", read_text)
        spec = importlib.util.spec_from_file_location("install_api", ROOT / "deploy/install/install_api.py")
        assert spec and spec.loader
        install_api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(install_api)
    install = ModelsInstall()
    for name, value in {
        "OPS_PLATFORM_URL": install.origin,
        "OPS_MODELS_URL": install.origin,
        "OPS_INSTALL_ADMIN_EMAIL": "first@x",
        "OPS_INSTALL_ADMIN_PASSWORD": ADMIN_PASSWORD,
        "OPS_INSTALL_SECRET_NAME": KEY_NAME,
        "OPS_INSTALL_SECRET_VALUE": "sk-on-the-machine",
    }.items():
        monkeypatch.setenv(name, value)
    failure = None
    try:
        install_api.secret()
    except (SystemExit, Exception) as e:
        failure = repr(e)
    install.server.shutdown()
    assert failure is None, failure
    assert [(path, value) for path, value, _ in install.saved] == [
        (f"/v1/provider-keys/{KEY_NAME}", "sk-on-the-machine")
    ]
    assert "sk-on-the-machine" not in capsys.readouterr().out
