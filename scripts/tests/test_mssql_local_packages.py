"""`deploy/database/mssql_local.sh test` keeps the client's installed packages in one volume per lock file: runs of two
branches with different locks never install over each other, and runs with the same lock share one install."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = "deploy/database/mssql_local.sh"

# Notes the arguments of the container that runs the tests, the one started with --name; the copy's checks read stdin.
DOCKER = """#!/bin/sh
case "$1 $*" in
  run*"--name ops-mssql-run-"*) printf '%s\\n' "$@" >> "$NOTED" ;;
  run*"-i "*) cat >/dev/null ;;
esac
"""


def _branch(at: Path, lock: str | None) -> Path:
    """A checkout holding the script and `lock` as its uv.lock."""
    (at / SCRIPT).parent.mkdir(parents=True)
    shutil.copy(ROOT / SCRIPT, at / SCRIPT)
    if lock is not None:
        (at / "uv.lock").write_text(lock)
    subprocess.run(["git", "init", "-q", str(at)], check=True)
    return at


@pytest.fixture
def stubs(tmp_path: Path) -> Path:
    folder = tmp_path / "bin"
    folder.mkdir()
    for name, body in (("docker", DOCKER), ("uv", "#!/bin/sh\n")):
        (folder / name).write_text(body)
        (folder / name).chmod(0o755)
    (tmp_path / "pw").write_text("Sw0rdfishStub")
    return tmp_path


def _run(stubs: Path, branch: Path) -> tuple[int, list[str]]:
    """The exit status of a run of `branch`, started from another folder, and the volumes mounted at /venv."""
    noted = stubs / "noted"
    noted.write_text("")
    env = {
        **os.environ,
        "PATH": f"{stubs / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "OPS_MSSQL_PASSWORD_FILE": str(stubs / "pw"),
        "NOTED": str(noted),
    }
    argv = ["bash", str(branch / SCRIPT), "test", "packages/ops_pii"]
    run = subprocess.run(argv, cwd=stubs, env=env, capture_output=True, timeout=60, check=False)
    return run.returncode, [a for a in noted.read_text().splitlines() if a.endswith(":/venv")]


def test_the_package_volume_follows_the_lock_file(stubs: Path) -> None:
    one = _run(stubs, _branch(stubs / "one", "version = 1\n"))
    same = _run(stubs, _branch(stubs / "same", "version = 1\n"))
    other = _run(stubs, _branch(stubs / "other", "version = 2\n"))
    assert [(status, len(volumes)) for status, volumes in (one, same, other)] == [(0, 1)] * 3, (one, same, other)
    assert one == same
    assert one != other


def test_a_checkout_without_a_lock_file_starts_no_run(stubs: Path) -> None:
    status, volumes = _run(stubs, _branch(stubs / "bare", None))
    assert status != 0 and volumes == [], (status, volumes)
