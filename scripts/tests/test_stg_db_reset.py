"""deploy/fly/stg_db_reset.sh and stg_db_restore.sh with every outside tool replaced by a stub that logs its command.
Failure modes: a reset or restore aimed at an app other than the one staging.env names; a run without CONFIRM=staging; a
drop that runs before the plan is printed, before the snapshot, or while the machines still hold connections; a reset
that deploys something other than origin/develop or leaves the roles teams' stale ids; a snapshot directory that grows
without bound. Nothing here reaches Fly or a database."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FILES = ("stg_db_reset.sh", "stg_db_restore.sh", "stg_env.sh", "stg_db.sh")
STUBS = {
    "fly": 'echo "fly $*" >> "$LOG"\n[ "$1 $2" != "machine list" ] || printf "m1\\nm2\\n"\n',
    "docker": 'echo "docker $*" >> "$LOG"\ncase "$*" in *pg_dump*) echo DUMP ;; esac',
    "psql": 'echo "psql $*" >> "$LOG"\n'
    'for a in "$@"; do case "$a" in *.sql) tr "\\n" " " < "$a" >> "$LOG"; echo >> "$LOG"; tr "\\n" " " < "$a";; '
    'esac; done\ncase "$*" in *relname*) echo agents_runs ;; esac\n',
    "nc": "exit 0\n",
}
DEPLOY_STUB = 'echo "stg_deploy REF=$REF GEN=${STG_SEED_GENERATE:-} ALLOW=${STG_ALLOW_NEW_MIGRATIONS:-}" >> "$LOG"\n'
SNAP_ID = "20261201T000000Z"


def setup(tmp: Path, pin: str = "") -> tuple[Path, Path, dict[str, str]]:
    repo = tmp / "repo"
    (repo / "deploy/fly").mkdir(parents=True)
    (repo / "deploy/images").mkdir(parents=True)
    for name in FILES:
        shutil.copy(ROOT / "deploy/fly" / name, repo / "deploy/fly" / name)
    (repo / "deploy/fly/stg_deploy.sh").write_text("#!/bin/sh\n" + DEPLOY_STUB)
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
        "STG_ROLES_TEAM=team_old\nSTG_ROLES_TEAM_2=team_old2\nSTG_ROLE_ADMIN_EMAIL=a@x\n"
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
    }
    return repo, conf, env


def run(
    tmp: Path, script: str = "stg_db_reset.sh", pin: str = "", **env: str
) -> tuple[subprocess.CompletedProcess[str], str, Path]:
    repo, conf, base = setup(tmp, pin)
    proc = subprocess.run(
        ["sh", str(repo / "deploy/fly" / script)],
        env={**base, **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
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
