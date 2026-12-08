"""A box that restarts (not a warm wake) comes back with a fresh /etc/hosts and every side service started again by
sprite-env. Use-case runs then died at startup on `socket.gaierror` (no `postgres` name) and postgres crash-looped on a
postmaster.pid naming a pid that another service now held."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SETUP = ROOT / "scripts" / "box-setup.sh"
STANDIN = ROOT / "scripts" / "box-standin-address.sh"


def fake_bin(tmp_path: Path, tools: dict[str, str]) -> str:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in tools.items():
        (bin_dir / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
        (bin_dir / name).chmod(0o755)
    return f"{bin_dir}:{os.environ['PATH']}"


def test_postgres_starts_after_a_restart_left_its_pid_file_behind(tmp_path: Path) -> None:
    body = re.search(r'define_service postgres "([^"]*)"', SETUP.read_text())
    assert body, "box-setup.sh defines no postgres service"
    box = tmp_path / "box"
    (box / "pg").mkdir(parents=True)
    (box / "pg-run").mkdir()
    # The pid the file names belongs to whichever service started first after the restart.
    (box / "pg" / "postmaster.pid").write_text("11\n")
    (box / "pg-run" / ".s.PGSQL.5432.lock").write_text("11\n")
    service = tmp_path / "postgres.sh"
    service.write_text("set -e\n" + body.group(1).replace("$BOX", str(box)) + "\n")
    path = fake_bin(
        tmp_path,
        {
            "pgrep": "exit 1",
            "postgres": 'pid="$2/postmaster.pid"\n'
            '[ ! -e "$pid" ] || { echo "lock file $pid already exists" >&2; exit 1; }\n'
            "echo started",
        },
    )
    out = subprocess.run(
        ["bash", str(service)], env={**os.environ, "PATH": path}, capture_output=True, text=True, check=False
    )
    assert out.returncode == 0 and "started" in out.stdout, out.stderr


def test_every_run_puts_back_the_side_service_names(tmp_path: Path) -> None:
    hosts = tmp_path / "hosts"
    # What a restarted sprite writes.
    hosts.write_text("127.0.0.1   localhost\n127.0.0.1   ops-ai-box-1\n")
    path = fake_bin(tmp_path, {"sudo": 'exec "$@"', "ip": "exit 0", "hostname": "echo 10.1.2.3 fdf::2"})
    env = {**os.environ, "PATH": path, "HOSTS_FILE": str(hosts)}
    for _ in range(2):  # Piped the way sprite-lane.sh sends it, on up and before every use-case run.
        out = subprocess.run(
            ["bash", "-s"], input=STANDIN.read_text(), env=env, capture_output=True, text=True, check=False
        )
        assert out.returncode == 0, out.stderr
    lines = hosts.read_text().splitlines()
    assert lines.count("127.0.0.1 postgres opa # ops-ai-box") == 1, lines
    assert lines.count("10.1.2.3 mailpit greenmail api.bank.test # ops-ai-box") == 1, lines
    assert "127.0.0.1   localhost" in lines


def test_a_branch_change_stops_the_console_and_clears_its_build(tmp_path: Path) -> None:
    """The stack's stop reaches only the console's pnpm parent; the next-server child kept serving the old build while
    the new branch's build wrote .next under it, so the page named chunks the server no longer had and every walk failed
    at /login with 'Failed to load chunk'."""
    text = SETUP.read_text()
    body = re.search(r"^reset_console\(\) \{\n(.*?)^\}\n", text, re.S | re.M)
    assert body, "box-setup.sh defines no reset_console"
    repo = tmp_path / "repo"
    (repo / "apps/console/.next/static/chunks").mkdir(parents=True)
    (repo / "apps/console/.next/static/chunks/old.js").write_text("old")
    log = tmp_path / "kills"
    path = fake_bin(tmp_path, {"pkill": f'echo "$@" >> {log}'})
    script = tmp_path / "run.sh"
    script.write_text(f"set -e\nREPO={repo}\nreset_console() {{\n{body.group(1)}}}\nreset_console\n")
    out = subprocess.run(
        ["bash", str(script)], env={**os.environ, "PATH": path}, capture_output=True, text=True, check=False
    )
    assert out.returncode == 0, out.stderr
    assert "next-server" in log.read_text() and "next start" in log.read_text()
    assert not (repo / "apps/console/.next").exists()
    # It runs after the checkout, only when the checkout moved.
    assert re.search(r'CHECKOUT_MOVED=1.*?git checkout.*?\[ "\$CHECKOUT_MOVED" = 1 \] && reset_console', text, re.S)


def test_failed_side_services_are_started_and_running_ones_left_alone(tmp_path: Path) -> None:
    """After a sleep sprite-env leaves opa and fakebank 'failed' (exit 137/143) and nothing restarts them, so `make up`
    died on ConnectionRefused. box-stack.sh's `side` mode (what sprite-lane.sh sends) is the one owner of starting
    them."""
    (tmp_path / "ops-ai").mkdir()
    log = tmp_path / "log"
    path = fake_bin(
        tmp_path,
        {
            "pg_isready": "exit 0",
            "sprite-env": f"""[ "$2" = list ] && {{
  echo '[{{"name": "opa"}}, {{"name": "fakebank"}}, {{"name": "postgres"}}]'; exit 0; }}
[ "$2" = get ] && {{ [ "$3" = postgres ] && echo '{{"status": "running"}}' || echo '{{"status": "failed"}}'; exit 0; }}
[ "$2" = start ] && [ "$3" = fakebank ] && exit 1
echo "$*" >> {log}""",
        },
    )
    script = ROOT / "scripts" / "box-stack.sh"
    env = {**os.environ, "PATH": path, "HOME": str(tmp_path)}
    out = subprocess.run(
        ["bash", "-s", "side"], input=script.read_text(), env=env, capture_output=True, text=True, check=False
    )
    assert out.returncode == 0, out.stderr
    assert log.read_text().splitlines() == ["services start opa"]
    assert out.stdout == "" and out.stderr.strip() == "box: could not start fakebank", (out.stdout, out.stderr)
    assert not (ROOT / "scripts" / "box-services-resume.sh").exists()
