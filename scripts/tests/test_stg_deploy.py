"""deploy/fly/stg_deploy.sh with every outside tool replaced by a stub that logs its command line. Failure modes: a
rollback that repeats the grants (a failed schema dump then fails the rollback too); a normal deploy that reuses a
pushed image (SKIP_BUILD=1) and so skips the grants; a deploy to an app without the OPENAI_API_KEY secret that goes on
to build and replace the machine. Nothing here reaches Fly or a database."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# What `fly secrets list --json` prints in flyctl v0.5.12: lower-case name, digest and status keys. The stub keeps that
# shape so the precheck is read against real output, not against whichever spelling the test author chose.
SECRETS_WITH_OPENAI = '[{"name":"OPENAI_API_KEY","digest":"3f9a1c5e7b2d4a60","status":"Deployed"}]'
SECRETS_WITHOUT_OPENAI = '[{"name":"DATABASE_URL","digest":"b7d20e91c4a85f13","status":"Deployed"}]'
STUBS = {
    "fly": 'echo "fly $*" >> "$LOG"\n'
    'case "$1 $2" in\n  "machine list") printf "m1\\nm2\\n" ;;\n'
    '  "ssh console") [ "$HEALTH" = up ] && echo "ok processes" || exit 1 ;;\n'
    '  "secrets list") if [ "$SECRETS" = missing ]; then\n'
    f"    echo '{SECRETS_WITHOUT_OPENAI}'\n  else\n    echo '{SECRETS_WITH_OPENAI}'\n  fi ;;\n"
    "esac\n",
    "docker": 'echo "docker $*" >> "$LOG"\n[ "$1" != port ] || echo 127.0.0.1:55432\n'
    'case "$*" in *pg_dump*) echo DUMP ;; esac\n',
    "make": 'echo "make $*" >> "$LOG"\n',
    "psql": 'echo "psql" >> "$LOG"\n',
    "nc": "exit 0\n",
}


def run(tmp: Path, lab_migration: bool = False, **env: str) -> tuple[subprocess.CompletedProcess[str], str]:
    repo = tmp / "repo"
    (repo / "deploy/fly").mkdir(parents=True)
    for name in ("stg_deploy.sh", "stg_env.sh", "stg_db.sh", "fly.toml"):
        shutil.copy(ROOT / "deploy/fly" / name, repo / "deploy/fly" / name)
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
