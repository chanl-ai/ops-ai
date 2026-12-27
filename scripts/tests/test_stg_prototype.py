"""`make stg-prototype-up` and `make stg-prototype-down` (deploy/fly/stg_prototype.sh) run from a copy of the repo's
deploy scripts against stand-ins for `fly` and for the secrets command (OPS_SECRETS_CMD). The stand-ins log every call
and refuse any command the script is not meant to make, so no Fly app, no secret and no database is ever touched.

Failure modes: a name that escapes the `<prefix>-proto-` namespace and reaches staging's own app; a prototype that
shares staging's database while carrying a migration develop lacks; a secret value on a terminal, a command line or a
log; a prototype left running after a failed step, or an existing prototype destroyed by a second `up` that refused;
`down` failing on an app that is already gone; and a sweep that destroys an app not yet expired or not a prototype."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = "stgtest-proto-pilot"
COPIED = (
    "deploy/fly/stg_prototype.sh",
    "deploy/fly/stg_env.sh",
    "deploy/fly/stg_db.sh",
    "deploy/fly/generate_keys.py",
    "deploy/fly/database_url.py",
    "deploy/fly/staging/apps.py",
    "deploy/fly/staging/stg_env.py",
    "deploy/images/chains",
    "deploy/images/service_keys.py",
    "scripts/env_pull.py",
)
CANARIES = ("CANARYDBPW", "CANARYADMIN", "CANARYLOGIN", "CANARYMODEL", "CANARYKEYS", "CANARYOPENAI", "CANARYROLES")
CHAINS = ("agents", "documents", "files", "kb", "models", "platform", "runner", "tools")
SECRETS = {
    "FILE_STAGING_ENV": "STG_APP_PREFIX=stgtest\nSTG_APP=stgtest-app\nSTG_DB_APP=stgtest-db\nSTG_FLY_ORG=stgtest-org\n",
    "FILE_STAGING_DB_URL_TXT": "postgres://stg:CANARYDBPW@db.internal:5432/ops?sslmode=disable\n",
    "FILE_STAGING_ADMIN_ENV": "OPS_BOOTSTRAP_ADMIN_EMAIL=a@example.test\nOPS_BOOTSTRAP_ADMIN_PASSWORD=CANARYADMIN\n",
    "FILE_STAGING_LOGINS_ENV": "".join(f"ops_{c}_runtime=CANARYLOGIN{c}\n" for c in CHAINS),
    "FILE_STAGING_MODELS_ENV": "OPS_MODELS_KEY_AGENTS=CANARYMODEL1\nOPS_MODELS_KEY_DOCUMENTS=CANARYMODEL2\n",
    "FILE_STAGING_KEYS_ENV": "OPS_SECRETS_KEY=CANARYKEYS\n",
    "FILE_STAGING_ROLES_ENV": "STG_ROLE_ADMIN_PASSWORD=CANARYROLES\n",
    "UNRELATED_NAME": "not a file secret",
}
FAKE_FLY = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_DIR/calls.log"
case "$1 $2" in
  "apps list")
    printf '['; sep=''
    for n in $(cat "$FAKE_DIR/apps.txt"); do printf '%s{"Name":"%s"}' "$sep" "$n"; sep=','; done
    printf ']\\n'; exit 0 ;;
  "apps create")
    echo "$3" >> "$FAKE_DIR/apps.txt"
    # FAKE_TAKEN: another run created the name first, so the listing holds an app this run did not make.
    [ "${FAKE_TAKEN:-}" != 1 ] || { echo "Error: Name has already been taken" >&2; exit 1; }
    [ "${FAKE_FAIL_ON:-}" != "apps create" ] || exit 1; exit 0 ;;
  "apps destroy")
    grep -vxF "$3" "$FAKE_DIR/apps.txt" > "$FAKE_DIR/apps.new" || true
    mv "$FAKE_DIR/apps.new" "$FAKE_DIR/apps.txt"; exit 0 ;;
  "machine list") cat "$FAKE_DIR/machines-$4.json" 2>/dev/null || echo '[]'; exit 0 ;;
  "secrets import") cat >> "$FAKE_DIR/stdin.log"; [ "${FAKE_FAIL_ON:-}" != "secrets import" ] || exit 1; exit 0 ;;
esac
echo "fake fly: unexpected: $*" >&2
exit 97
"""
FAKE_SECRETS = """#!/bin/sh
printf 'secretsmgr %s\\n' "$*" >> "$FAKE_DIR/secrets.log"
[ "$*" != "ops-ai stg" ] || { cat "$FAKE_DIR/secrets.json"; exit 0; }
echo "fake secretsmgr: unexpected: $*" >&2
exit 97
"""
# What stg_deploy.sh does that matters here: it runs the database guard its grants step runs (stg_db.sh), it is handed
# the expiry, and fly.toml's [metadata] turns that into machine metadata, which the stand-in writes as fly would.
FAKE_DEPLOY = """#!/bin/sh
echo STG_DEPLOY >> "$FAKE_DIR/calls.log"
dir=$(cd "$(dirname "$0")" && pwd)
guard=$( (. "$dir/stg_env.sh"; . "$dir/stg_db.sh"; stg_require_staging_app; echo ok) 2>&1 | tail -1)
echo "app=$STG_APP file=$(grep '^STG_APP=' "$OPS_STAGING_CONFIG/staging.env") guard=$guard skip_walk=${SKIP_WALK:-} \\
allow=${STG_ALLOW_NEW_MIGRATIONS:-} expires=${STG_PROTO_EXPIRES:-}" >> "$FAKE_DIR/deploy.log"
[ "$guard" = ok ] || exit 2
if [ "${FAKE_NO_EXPIRY:-}" != 1 ]; then
  printf '[{"config":{"metadata":{"proto_expires":"%s"}}}]\\n' "$STG_PROTO_EXPIRES" > "$FAKE_DIR/machines-$STG_APP.json"
fi
exit "${FAKE_DEPLOY_EXIT:-0}"
"""


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True)


def run(
    tmp_path: Path,
    mode: str = "up",
    *,
    migration: bool = False,
    apps: tuple[str, ...] = (),
    machines: dict[str, str] | None = None,
    via_make: bool = False,
    **given: str,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """`via_make` starts the real `stg-prototype-<mode>` target of make/staging.mk, with the real make/python.mk beside
    it (which defines KEEP), instead of the script, so a variable make also sets reaches the script as make sends it."""
    repo, bin_dir, conf, fake, tmp = (tmp_path / d for d in ("repo", "bin", "conf", "fake", "tmp"))
    for d in (bin_dir, conf, fake, tmp):
        d.mkdir(parents=True)
    for name in COPIED:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        if (ROOT / name).exists():
            shutil.copy(ROOT / name, repo / name)
        else:  # the script under test is missing: the run then fails for that reason, not for a missing copy source
            (repo / name).write_text("")
    (repo / "deploy/fly/stg_deploy.sh").write_text(FAKE_DEPLOY)
    if via_make:
        (repo / "make").mkdir()
        for name in ("make/python.mk", "make/staging.mk"):
            shutil.copy(ROOT / name, repo / name)
        (repo / "Makefile").write_text("ROOT := $(CURDIR)\ninclude make/python.mk\ninclude make/staging.mk\n")
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    if migration:
        (repo / "services/x/migrations/versions").mkdir(parents=True)
        (repo / "services/x/migrations/versions/0001_x.py").write_text("revision = '0001'\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "migration")
    for name, text in (("fly", FAKE_FLY), ("secretsmgr", FAKE_SECRETS)):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    (conf / "staging.env").write_text(
        "STG_APP_PREFIX=stgtest\nSTG_APP=stgtest-app\nSTG_DB_APP=stgtest-db\nSTG_FLY_ORG=stgtest-org\n"
    )
    (fake / "apps.txt").write_text("".join(f"{a}\n" for a in ("stgtest-app", "stgtest-db", *apps)))
    (fake / "secrets.json").write_text(json.dumps(SECRETS))
    for app, text in (machines or {}).items():
        (fake / f"machines-{app}.json").write_text(text)
    for log in ("calls.log", "secrets.log", "stdin.log", "deploy.log"):
        (fake / log).touch()
    # MAKEFLAGS and its kin come from the make that runs the script tests and would steer the one this test starts.
    dropped = {"DRY", "KEEP", "PROTO_KEEP", "MAKEFLAGS", "MFLAGS", "MAKELEVEL"}
    kept = {k: v for k, v in os.environ.items() if not k.startswith(("STG_", "PG", "FAKE_")) and k not in dropped}
    env = {
        **kept,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "OPS_STAGING_CONFIG": str(conf),
        "TMPDIR": str(tmp),
        "FAKE_DIR": str(fake),
        "STG_PROTO_PYTHON": sys.executable,
        "OPS_SECRETS_CMD": "secretsmgr {project} {config}",
        "SECRETS_PROJECT": "ops-ai",
        "OPENAI_API_KEY": "CANARYOPENAI",
        "NAME": "pilot",
        **given,
    }
    command = ["make", "-s", "-C", str(repo), f"stg-prototype-{mode}"] if via_make else None
    done = subprocess.run(
        command or ["sh", str(repo / "deploy/fly/stg_prototype.sh"), mode],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        stdin=subprocess.DEVNULL,
    )
    return done, fake


def calls(fake: Path) -> list[str]:
    return (fake / "calls.log").read_text().splitlines()


def leaked(done: subprocess.CompletedProcess[str], fake: Path) -> list[str]:
    seen = done.stdout + done.stderr + (fake / "calls.log").read_text() + (fake / "secrets.log").read_text()
    seen += (fake / "deploy.log").read_text()
    return [c for c in CANARIES if c in seen]


@pytest.mark.parametrize(
    ("mode", "given", "why"),
    [
        ("up", {"NAME": ""}, "no name"),
        ("up", {"NAME": "Bad Name"}, "a name that is not a plain word"),
        ("up", {"NAME": "../app"}, "a name that climbs out of the prefix"),
        ("up", {"NAME": "x" * 30}, "a name too long for the app name"),
        ("up", {"STG_ALLOW_NEW_MIGRATIONS": "1"}, "a deploy told to accept new migrations on a shared database"),
        ("up", {"SECRETS_PROJECT": ""}, "no secrets project (never defaulted)"),
        ("up", {"OPS_SECRETS_CMD": ""}, "no secrets command to read staging's files with"),
        ("up", {"OPENAI_API_KEY": ""}, "no provider key, which stg_deploy.sh would refuse after the build"),
        ("down", {"NAME": ""}, "a down with no name and no EXPIRED"),
        ("down", {"NAME": "a b"}, "a down with a name that is not a plain word"),
    ],
)
def test_a_request_that_cannot_be_right_stops_before_fly_or_the_secrets_command_is_called(
    tmp_path: Path, mode: str, given: dict[str, str], why: str
) -> None:
    """Fails when a bad name, a missing input or a forbidden flag reaches fly or the secrets command: an app outside the
    `<prefix>-proto-` namespace could then be created or destroyed, or a build could start that must fail later."""
    done, fake = run(tmp_path, mode, **given)
    assert done.returncode == 2, f"{why}: {done.stdout + done.stderr}"
    asked = (fake / "secrets.log").read_text()
    assert calls(fake) == [] and asked == "", f"{why}: fly or the secrets command was called"


@pytest.mark.parametrize("dry", ["1", "true"])
def test_a_dry_run_prints_every_step_for_the_prototype_app_alone_and_runs_none(tmp_path: Path, dry: str) -> None:
    """Fails when DRY=1 runs a command, leaves a step out of the plan, plans a command against staging's own app or its
    database app, or prints a secret value."""
    done, fake = run(tmp_path, DRY=dry)
    assert done.returncode == 0, done.stdout + done.stderr
    assert calls(fake) == [] and (fake / "secrets.log").read_text() == "", "DRY=1 ran a command"
    plan = [line for line in done.stdout.splitlines() if line.startswith("+ ")]
    steps = ("secretsmgr ops-ai stg", "apps create", "apps.py one-secrets", "OPENAI_API_KEY=<masked>")
    for step in (*steps, "stg_deploy.sh", "apps destroy"):
        assert any(step in line for line in plan), f"{step!r} is not in the plan:\n{done.stdout}"
    fly_lines = [line for line in plan if " fly " in f" {line[2:]}"]
    assert fly_lines and all(APP in line or "apps list" in line for line in fly_lines), fly_lines
    assert not [line for line in plan if "stgtest-app" in line or "stgtest-db" in line], plan
    assert leaked(done, fake) == []


@pytest.mark.parametrize("dry", ["0", "1"])
def test_a_migration_develop_lacks_is_refused_in_one_line_before_anything_is_created(tmp_path: Path, dry: str) -> None:
    """Fails when a prototype that shares staging's database is built from a branch with a migration develop, main and
    release/* lack (every later develop deploy would then fail its migrate step), or the refusal comes after a call."""
    done, fake = run(tmp_path, migration=True, DRY=dry)
    assert done.returncode == 2, done.stdout + done.stderr
    assert "migration" in done.stderr and len(done.stderr.strip().splitlines()) <= 3, done.stderr
    assert calls(fake) == [] and (fake / "secrets.log").read_text() == ""


@pytest.mark.parametrize("keep", [False, True])
def test_up_runs_each_step_in_order_with_no_value_shown_and_ends_the_app_unless_kept(
    tmp_path: Path, keep: bool
) -> None:
    """Fails when a secret value reaches the output, a command line or a log; when the deploy is handed staging's own
    app, the walk is not skipped, the throwaway config fails the database guard, or the expiry is not two hours out;
    when the secrets are not imported before the deploy; when the throwaway folder of secrets stays on disk; or when the
    app is not destroyed at exit (or is destroyed although PROTO_KEEP=1)."""
    before = int(time.time())
    done, fake = run(tmp_path, **({"PROTO_KEEP": "1"} if keep else {}))
    assert done.returncode == 0, done.stdout + done.stderr
    assert leaked(done, fake) == [], "a secret value was shown"
    stdin = (fake / "stdin.log").read_text()
    for canary in ("CANARYDBPW", "CANARYLOGINagents", "CANARYMODEL1", "CANARYADMIN", "CANARYOPENAI"):
        assert canary in stdin, f"{canary} never reached `fly secrets import`: the no-leak check above proves nothing"
    made = calls(fake)
    create = made.index(f"apps create {APP} --org stgtest-org --yes")
    imports = [i for i, c in enumerate(made) if c.startswith("secrets import")]
    deploy = made.index("STG_DEPLOY")
    assert create < min(imports) and max(imports) < deploy, made
    assert all(f"-a {APP}" in made[i] for i in imports), made
    (record,) = (fake / "deploy.log").read_text().splitlines()
    assert f"app={APP} file=STG_APP={APP} guard=ok skip_walk=1 allow= expires=" in record, record
    expires = int(record.rsplit("expires=", 1)[1])
    assert before + 7200 - 5 <= expires <= int(time.time()) + 7200, "the expiry is not two hours out"
    assert list((tmp_path / "tmp").iterdir()) == [], "the throwaway folder of secrets stayed on disk"
    if keep:
        assert not any(c.startswith("apps destroy") for c in made), made
        assert "stg-prototype-down" in done.stdout and "NAME=pilot" in done.stdout, done.stdout
    else:
        assert made[-1] == f"apps destroy {APP} --yes", made


@pytest.mark.parametrize(
    "fails",
    [
        {"FAKE_FAIL_ON": "secrets import"},
        {"FAKE_DEPLOY_EXIT": "1"},
        {"FAKE_FAIL_ON": "apps create"},
        # PROTO_KEEP=1 keeps the app of a run that succeeded. A failed run's app has no expiry on its machine yet (the
        # deploy did not finish, or the expiry did not reach it), so no sweep would ever end it.
        {"PROTO_KEEP": "1", "FAKE_DEPLOY_EXIT": "1"},
        {"PROTO_KEEP": "1", "FAKE_NO_EXPIRY": "1"},
    ],
)
def test_a_failed_step_destroys_the_app_and_leaves_no_secrets_behind(tmp_path: Path, fails: dict[str, str]) -> None:
    """Fails when a run that stops at the secrets, the deploy, the expiry check or the app's creation leaves the app
    running, with PROTO_KEEP=1 too (it would be billed and share staging's database until someone found it), or leaves
    the folder of pulled secrets on disk."""
    done, fake = run(tmp_path, **fails)
    assert done.returncode != 0, done.stdout + done.stderr
    made = calls(fake)
    assert f"apps destroy {APP} --yes" in made and made.index(
        f"apps create {APP} --org stgtest-org --yes"
    ) < made.index(f"apps destroy {APP} --yes"), made
    assert list((tmp_path / "tmp").iterdir()) == []
    assert leaked(done, fake) == []


def test_the_make_target_keeps_the_app_when_the_variable_named_in_its_help_is_set(tmp_path: Path) -> None:
    """Fails when the variable that keeps the app is one a make file also sets. make/python.mk defines KEEP, so
    `KEEP=1 make stg-prototype-up` handed the script that file's command line, not 1, and ended the app it was told
    to keep; a test that starts the script alone sets KEEP itself and cannot see it."""
    done, fake = run(tmp_path, via_make=True, PROTO_KEEP="1")
    assert done.returncode == 0, done.stdout + done.stderr
    made = calls(fake)
    assert not any(c.startswith("apps destroy") for c in made), made
    assert "kept" in done.stdout and "stg-prototype-down NAME=pilot" in done.stdout, done.stdout


def test_a_create_that_loses_the_name_to_another_run_leaves_that_runs_app_alone(tmp_path: Path) -> None:
    """Fails when a failed `fly apps create` ends the app of the name, though the failure says another run made it
    (two `up` of one NAME at once pass the existence check, and the loser would destroy the winner mid-deploy)."""
    done, fake = run(tmp_path, FAKE_TAKEN="1")
    assert done.returncode != 0, done.stdout + done.stderr
    assert not any(c.startswith("apps destroy") for c in calls(fake)), calls(fake)
    assert APP in (fake / "apps.txt").read_text().split(), "the other run's app was removed"
    assert "already been taken" in done.stderr, done.stderr


def test_an_existing_app_of_that_name_is_refused_and_never_destroyed(tmp_path: Path) -> None:
    """Fails when a second `up` of a name whose prototype is still in use tears that prototype down on its way out."""
    done, fake = run(tmp_path, apps=(APP,))
    assert done.returncode == 2 and "exists" in done.stderr, done.stdout + done.stderr
    assert not any(c.startswith(("apps create", "apps destroy", "secrets")) for c in calls(fake)), calls(fake)


def test_down_twice_ends_the_app_once_and_both_runs_exit_0(tmp_path: Path) -> None:
    """Fails when down errors on an app that is already gone (the exit trap of a failed up would then hide the real
    failure) or destroys it twice."""
    first, fake = run(tmp_path, "down", apps=(APP,))
    assert first.returncode == 0, first.stdout + first.stderr
    again = subprocess.run(
        ["sh", str(tmp_path / "repo/deploy/fly/stg_prototype.sh"), "down"],
        env={
            **os.environ,
            "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
            "OPS_STAGING_CONFIG": str(tmp_path / "conf"),
            "FAKE_DIR": str(fake),
            "NAME": "pilot",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert again.returncode == 0, again.stdout + again.stderr
    assert [c for c in calls(fake) if c.startswith("apps destroy")] == [f"apps destroy {APP} --yes"]


def test_the_expired_sweep_destroys_only_expired_prototypes(tmp_path: Path) -> None:
    """Fails when the sweep destroys a prototype that has not expired, one with no recorded expiry, staging's own apps
    (even with an expired mark on them) or a prototype of another prefix."""
    now = int(time.time())

    def mark(at: int) -> str:
        return json.dumps([{"config": {"metadata": {"proto_expires": str(at)}}}])

    done, fake = run(
        tmp_path,
        "down",
        apps=("stgtest-proto-old", "stgtest-proto-fresh", "stgtest-proto-none", "other-proto-old"),
        machines={
            "stgtest-proto-old": mark(now - 60),
            "stgtest-proto-fresh": mark(now + 3600),
            "stgtest-app": mark(now - 60),
            "stgtest-db": mark(now - 60),
            "other-proto-old": mark(now - 60),
        },
        EXPIRED="1",
        NAME="",
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert [c for c in calls(fake) if c.startswith("apps destroy")] == ["apps destroy stgtest-proto-old --yes"]
    assert "stgtest-proto-none" in done.stdout and "no expiry" in done.stdout, done.stdout


def test_up_first_ends_every_expired_prototype_and_keeps_a_live_one(tmp_path: Path) -> None:
    """Fails when `up` leaves a kept or killed prototype past its expiry running (nothing else sweeps on a schedule, so
    it would be billed and share staging's database), or sweeps after creating its own app, or ends one still live."""
    now = int(time.time())

    def mark(at: int) -> str:
        return json.dumps([{"config": {"metadata": {"proto_expires": str(at)}}}])

    done, fake = run(
        tmp_path,
        apps=("stgtest-proto-old", "stgtest-proto-fresh"),
        machines={"stgtest-proto-old": mark(now - 60), "stgtest-proto-fresh": mark(now + 3600)},
    )
    assert done.returncode == 0, done.stdout + done.stderr
    made = calls(fake)
    destroyed = [c for c in made if c.startswith("apps destroy")]
    assert destroyed == ["apps destroy stgtest-proto-old --yes", f"apps destroy {APP} --yes"], made
    assert made.index("apps destroy stgtest-proto-old --yes") < made.index(f"apps create {APP} --org stgtest-org --yes")
