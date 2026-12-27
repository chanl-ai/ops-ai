"""`deploy/database/mssql_local.sh test` masks the server's password in what the run prints. The mask must pass each
line on as it arrives: a healthy run that prints nothing for 15 minutes is stopped by whoever watches it."""

import os
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "Sw0rdfishStub"
HOLD_SECONDS = 20

# The run container is the one started with --name: it prints a line, then stays busy as a long test run does.
DOCKER = f"""#!/bin/sh
case "$1 $*" in
  run*"--name ops-mssql-run-"*)
    echo "first line, password $MSSQL_SA_PASSWORD"; sleep {HOLD_SECONDS}; echo "last line" ;;
  run*"-i "*) cat >/dev/null ;;
  port*) echo 127.0.0.1:1 ;;
esac
"""


def test_a_line_of_a_run_shows_masked_before_the_run_ends(tmp_path: Path) -> None:
    for name, body in (("docker", DOCKER), ("uv", "#!/bin/sh\n")):
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o755)
    secret = tmp_path / "pw"
    secret.write_text(PASSWORD)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "OPS_MSSQL_PASSWORD_FILE": str(secret)}
    started = time.monotonic()
    run = subprocess.Popen(
        ["bash", "deploy/database/mssql_local.sh", "test", "packages/ops_pii"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert run.stdout
    try:
        first = run.stdout.readline()
        first_at = time.monotonic() - started
        rest = run.stdout.read()
        ended_at = time.monotonic() - started
    finally:
        run.wait(timeout=120)
    assert (first, rest, run.returncode) == ("first line, password ***\n", "last line\n", 0)
    assert ended_at - first_at > HOLD_SECONDS / 2, f"first line after {first_at:.0f}s, end after {ended_at:.0f}s"
