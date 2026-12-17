"""deploy/fly/check_staging_env.py, and where stg_deploy.sh calls it. The host refuses to start while a ${NAME} in
processes.toml is unset, which used to show only after the image build (about 10 minutes). Failure modes: a run that
names only the first unset variable, or one that names a variable that is set; a refusal of a machine the host would
start (a secret, a fly.toml [env] value, or an optional name env.sh exports empty); a name that waits in the private
staging files not told apart from one that exists nowhere, or a value printed; an env.sh that fails and is refused
without saying why; and a deploy that reads processes.toml from origin/develop instead of the commit it ships, or goes
on to build after the check refuses. Nothing here reaches Fly or a database.

The script's command line: --root <dir holding deploy/fly/processes.toml, fly.toml and env.sh> --fly-secrets <file, or -
for stdin: `fly secrets list --json`> [--config-dir <dir holding the private staging-*.env files>]. Exit 0 when the host
would start, 2 with the reason on stderr when it would not."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECK = ROOT / "deploy/fly/check_staging_env.py"

# Two processes that each need a key and share one that is on the app.
NEEDS_MODEL_KEYS = """
[process.kb]
command = ["true"]
env = { OPS_MODELS_KEY = "${OPS_MODELS_KEY_KB}", OPS_SECRETS_KEY = "${OPS_SECRETS_KEY}" }

[process.documents]
command = ["true"]
env = { OPS_MODELS_KEY = "${OPS_MODELS_KEY_DOCUMENTS}" }
"""
ONE_SECRET = """
[process.platform]
command = ["true"]
env = { OPS_SECRETS_KEY = "${OPS_SECRETS_KEY}" }
"""
# One name from a Fly secret, one from fly.toml [env], and the optional lab pair, which env.sh exports as empty when the
# secrets are unset so the host still starts.
EVERY_SOURCE = """
[process.platform]
command = ["true"]
env = { OPS_SECRETS_KEY = "${OPS_SECRETS_KEY}", OPS_CONSOLE_URL = "${OPS_CONSOLE_URL}" }

[process.risklab]
command = ["true"]
env = { OPS_RISK_LAB_USER = "${OPS_RISK_LAB_USER}", OPS_RISK_LAB_KEY = "${OPS_RISK_LAB_KEY}" }
"""
RISK_LAB_ENV_SH = 'export OPS_RISK_LAB_USER="${OPS_RISK_LAB_USER:-}"\nexport OPS_RISK_LAB_KEY="${OPS_RISK_LAB_KEY:-}"\n'


def secrets_json(names: list[str]) -> str:
    """What `fly secrets list --json` prints in flyctl v0.5: a name, a digest and a status per secret, never a value."""
    return json.dumps([{"name": n, "digest": "3f9a1c5e7b2d4a60", "status": "Deployed"} for n in names])


def write_tree(root: Path, processes: str, fly_env: str = "", env_sh: str | None = None) -> None:
    fly = root / "deploy/fly"
    fly.mkdir(parents=True, exist_ok=True)
    (fly / "processes.toml").write_text(processes)
    (fly / "fly.toml").write_text(f'app = "stgtest-app"\n\n[env]\n{fly_env}')
    if env_sh is not None:
        (fly / "env.sh").write_text(env_sh)


def check(
    tmp_path: Path,
    processes: str,
    secrets: list[str],
    *,
    fly_env: str = "",
    env_sh: str | None = None,
    staging_files: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """The script on a tree built from `processes`, with the app's secrets named in `secrets`. Python exits 2 for a
    script that does not exist, the code a refusal uses, so each refusal test also reads what stderr says."""
    write_tree(tmp_path / "tree", processes, fly_env, env_sh)
    listing = tmp_path / "fly-secrets.json"
    listing.write_text(secrets_json(secrets))
    command = [sys.executable, str(CHECK), "--root", str(tmp_path / "tree"), "--fly-secrets", str(listing)]
    if staging_files is not None:
        conf = tmp_path / "conf"
        conf.mkdir()
        for name, text in staging_files.items():
            (conf / name).write_text(text)
        command += ["--config-dir", str(conf)]
    return subprocess.run(
        command, env={"PATH": os.environ["PATH"]}, cwd=tmp_path, capture_output=True, text=True, check=False, timeout=60
    )


def test_every_unset_variable_is_named_and_a_set_one_is_not(tmp_path: Path) -> None:
    done = check(tmp_path, NEEDS_MODEL_KEYS, secrets=["OPS_SECRETS_KEY"])
    assert done.returncode == 2, done.stdout + done.stderr
    for name in ("OPS_MODELS_KEY_KB", "OPS_MODELS_KEY_DOCUMENTS"):
        assert name in done.stderr, f"{name} is unset and not named:\n{done.stderr}"
    assert "OPS_SECRETS_KEY" not in done.stderr, done.stderr


def test_a_name_from_a_secret_from_fly_toml_or_exported_empty_by_env_sh_is_set(tmp_path: Path) -> None:
    done = check(
        tmp_path,
        EVERY_SOURCE,
        secrets=["OPS_SECRETS_KEY"],
        fly_env='  OPS_CONSOLE_URL = "https://stgtest-app.fly.dev"\n',
        env_sh=RISK_LAB_ENV_SH,
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_name_in_the_staging_files_is_told_apart_from_one_that_exists_nowhere_and_no_value_is_printed(
    tmp_path: Path,
) -> None:
    files = {
        "staging-admin.env": "# private\nOPS_MODELS_KEY_KB=value-9f3a1c-of-the-key-in-the-file\nOTHER=value-77be02\n"
    }
    done = check(tmp_path, NEEDS_MODEL_KEYS, secrets=["OPS_SECRETS_KEY"], staging_files=files)
    assert done.returncode == 2, done.stdout + done.stderr
    lines = done.stderr.splitlines()
    in_files = [ln for ln in lines if "OPS_MODELS_KEY_KB" in ln and "OPS_MODELS_KEY_DOCUMENTS" not in ln]
    nowhere = [ln for ln in lines if "OPS_MODELS_KEY_DOCUMENTS" in ln and "OPS_MODELS_KEY_KB" not in ln]
    assert any("one-secrets" in ln for ln in in_files), f"no line says to stage the file's name:\n{done.stderr}"
    assert nowhere, f"the name that is in no file is not on a line of its own:\n{done.stderr}"
    for value in ("value-9f3a1c-of-the-key-in-the-file", "value-77be02"):
        assert value not in done.stdout + done.stderr, "a value from a staging file was printed"


def test_an_env_sh_that_fails_is_refused_with_what_it_printed(tmp_path: Path) -> None:
    reason = "env.sh could not read the mounted key file"
    done = check(tmp_path, ONE_SECRET, secrets=["OPS_SECRETS_KEY"], env_sh=f'echo "{reason}" >&2\nexit 3\n')
    assert done.returncode == 2, done.stdout + done.stderr
    assert reason in done.stderr, done.stderr


def deploy(
    tmp_path: Path, at_develop: str, at_head: str, secrets: list[str]
) -> tuple[subprocess.CompletedProcess[str], str]:
    """stg_deploy.sh from a copy of its scripts in a repository whose HEAD is one commit past origin/develop, run
    against a fake `fly` that logs each call and ends the run at the first one it does not know (the build)."""
    repo, bin_dir, conf = tmp_path / "repo", tmp_path / "bin", tmp_path / "conf"
    (repo / "deploy/host").mkdir(parents=True)
    write_tree(repo, at_develop, env_sh="# nothing is exported\n")
    for name in ("stg_deploy.sh", "stg_env.sh", "stg_db.sh", "check_staging_env.py"):
        # The check is copied only when it exists, so a tree without it fails on the build it reaches, not on this copy.
        if (ROOT / "deploy/fly" / name).exists():
            shutil.copy(ROOT / "deploy/fly" / name, repo / "deploy/fly" / name)
    shutil.copy(ROOT / "deploy/host/ops_host.py", repo / "deploy/host/ops_host.py")
    # Caddy's validation has its own tests; this run is about what comes before it.
    (repo / "deploy/fly/check_caddyfile.sh").write_text("exit 0\n")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git[:3], "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "develop"], check=True)
    subprocess.run([*git, "update-ref", "refs/remotes/origin/develop", "HEAD"], check=True)
    (repo / "deploy/fly/processes.toml").write_text(at_head)
    subprocess.run([*git, "commit", "-qam", "branch"], check=True)
    bin_dir.mkdir()
    conf.mkdir()
    stubs = {
        "fly": 'echo "fly $*" >> "$FAKE_FLY_LOG"\n'
        '[ "$1 $2" != "secrets list" ] || { printf \'%s\' "$FAKE_FLY_SECRETS"; exit 0; }\nexit 99\n',
        "docker": "exit 0\n",
        # The check needs tomllib; the python3 on PATH may be older than the one the tests run on.
        "python3": f'exec "{sys.executable}" "$@"\n',
    }
    for name, body in stubs.items():
        (bin_dir / name).write_text("#!/bin/sh\n" + body)
        (bin_dir / name).chmod(0o755)
    (conf / "staging.env").write_text("STG_APP_PREFIX=stgtest\nSTG_APP=stgtest-app\nSTG_DB_APP=stgtest-db\n")
    log = tmp_path / "fly.log"
    log.touch()
    proc = subprocess.run(
        ["sh", str(repo / "deploy/fly/stg_deploy.sh")],
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "OPS_STAGING_CONFIG": str(conf),
            "FAKE_FLY_LOG": str(log),
            "FAKE_FLY_SECRETS": secrets_json(secrets),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        stdin=subprocess.DEVNULL,
    )
    return proc, log.read_text()


def test_a_deploy_reads_the_commit_it_ships_and_stops_before_the_build_when_it_needs_a_name_the_app_lacks(
    tmp_path: Path,
) -> None:
    # develop's processes.toml needs only a name the app has; the commit being deployed adds one it does not. The
    # OPENAI_API_KEY secret is on the app, so the refusal under test is the one for the added name.
    added = ONE_SECRET + '\n[process.branch]\ncommand = ["true"]\nenv = { SETTING = "${OPS_BRANCH_ONLY_SETTING}" }\n'
    done, calls = deploy(tmp_path, ONE_SECRET, added, secrets=["OPENAI_API_KEY", "OPS_SECRETS_KEY"])
    assert "fly deploy" not in calls, f"the deploy went on to build with a name unset:\n{calls}"
    assert done.returncode == 2, done.stdout + done.stderr
    assert "OPS_BRANCH_ONLY_SETTING" in done.stderr, done.stderr
