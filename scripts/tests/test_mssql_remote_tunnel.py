"""`deploy/database/mssql_remote.sh test` asks the server for an answer through the tunnel before it runs the tests.
Failure modes: a tunnel that takes connections and passes nothing on read as a working one, so every test waits for its
timeout; one that is replaced again and again, or tests run although no tunnel answers; a working tunnel, which other
runs share, replaced under them because the client itself could not run, because the server missed one question, or
because another run had just put it there; a stop that does not say what the client was told; and a pid file whose
number now belongs to another process, which gets killed. The
real script runs from a copy beside a stand-in mssql_local.sh, with stand-ins for `fly` and `docker`: nothing here
reaches Fly, a database or a container."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = "tunneltest-test-mssql"

# `fly proxy <port>:1433 -a <app>`: logs its pid and arguments, then listens on LISTEN_PORT. LISTENER=answers sends a
# byte to every connection; silent takes the connection and sends nothing. It ends by itself after a minute.
LISTENER = f"""#!{sys.executable} -IS
import os, socket, sys, time
with open(os.environ["FLY_LOG"], "a") as log:
    log.write(f"{{os.getpid()}} {{' '.join(sys.argv[1:])}}\\n")
if sys.argv[1:2] == ["proxy"]:
    server = socket.create_server(("127.0.0.1", int(os.environ["LISTEN_PORT"])))
    server.settimeout(1)
    held, end = [], time.monotonic() + 60
    while time.monotonic() < end:
        try:
            held.append(server.accept()[0])
            if os.environ["LISTENER"] == "answers":
                held[-1].sendall(b"1")
        except OSError:
            pass
"""
# The sqlcmd client: succeeds only when the server it is pointed at (-S host,port) sends something, and else ends on the
# line sqlcmd prints. ANSWER names what else happens: `down` and `login` are Docker not running and a refused password;
# `misses` fails the first question only; `swapped` is another run that replaces the proxy during the second one.
DOCKER = f"""#!{sys.executable} -IS
import os, signal, socket, subprocess, sys, time
if sys.argv[1] == "run":
    mode, asked = os.environ.get("ANSWER", ""), 0
    if mode:
        with open(os.environ["ASKED_LOG"], "a+") as log:
            log.write("asked\\n")
            log.seek(0)
            asked = len(log.readlines())
    if mode == "down":
        print("docker: Cannot connect to the Docker daemon. Is the docker daemon running?", file=sys.stderr)
        sys.exit(125)
    if mode == "login":
        print("Sqlcmd: Error: Microsoft ODBC Driver 18 for SQL Server : Login failed for user 'sa'..", file=sys.stderr)
        sys.exit(1)
    if mode == "misses" and asked == 1:
        sys.exit(1)
    if mode == "swapped" and asked == 2:
        with open(os.environ["PID_FILE"]) as named:
            os.kill(int(named.read()), signal.SIGKILL)
        time.sleep(0.2)
        port = os.environ["LISTEN_PORT"]
        # Starts as another run's proxy: its own log, and it answers.
        env = dict(os.environ, LISTENER="answers", FLY_LOG=os.environ["OTHER_LOG"])
        new = subprocess.Popen(["fly", "proxy", port + ":1433", "-a", "other-run"], env=env, start_new_session=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with open(os.environ["PID_FILE"], "w") as named:
            named.write(str(new.pid))
        for _ in range(100):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", int(port))) == 0:
                    break
            time.sleep(0.02)
        sys.exit(1)
    port = int(sys.argv[sys.argv.index("-S") + 1].split(",")[1])
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3) as conn:
            if conn.recv(1):
                sys.exit(0)
    except OSError:
        pass
    print("Sqlcmd: Error: Microsoft ODBC Driver 18 for SQL Server : Login timeout expired.", file=sys.stderr)
    sys.exit(1)
"""
MSSQL_LOCAL = '#!/bin/sh\n[ "$1" != test ] || echo "$* on $OPS_MSSQL_ADDR" >> "$TESTS_LOG"\n'


def executable(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


def free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as server:
        return server.getsockname()[1]


@dataclass
class Tunnel:
    tmp: Path
    port: int = field(default_factory=free_port)
    started: list[subprocess.Popen[bytes]] = field(default_factory=list)

    def __post_init__(self) -> None:
        (self.tmp / "conf").mkdir()
        (self.tmp / "conf/staging.env").write_text("STG_APP_PREFIX=tunneltest\n")
        (self.tmp / "conf/test-mssql-sa.txt").write_text("stub")
        executable(self.tmp / "bin/fly", LISTENER)
        executable(self.tmp / "bin/docker", DOCKER)
        executable(self.tmp / "repo/deploy/database/mssql_local.sh", MSSQL_LOCAL)
        shutil.copy(ROOT / "deploy/database/mssql_remote.sh", self.tmp / "repo/deploy/database/mssql_remote.sh")

    def env(self, listener: str, fly_log: str) -> dict[str, str]:
        return {
            "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(self.tmp),
            "OPS_STAGING_CONFIG": str(self.tmp / "conf"),
            "OPS_MSSQL_REMOTE_PORT": str(self.port),
            "LISTEN_PORT": str(self.port),
            "LISTENER": listener,
            "FLY_LOG": str(self.tmp / fly_log),
            "TESTS_LOG": str(self.tmp / "tests.log"),
            "ASKED_LOG": str(self.tmp / "asked.log"),
            "OTHER_LOG": str(self.tmp / "other.log"),
            "PID_FILE": str(self.tmp / "conf/test-mssql-proxy.pid"),
        }

    def running(self, listener: str, program: str = "fly", named_port: int | None = None) -> subprocess.Popen[bytes]:
        """A process that holds the port and is named by the pid file, as an earlier run would have left it."""
        command = [str(executable(self.tmp / "bin" / program, LISTENER)), "proxy", f"{named_port or self.port}:1433"]
        proc = subprocess.Popen([*command, "-a", APP], env=self.env(listener, "earlier.log"))
        self.started.append(proc)
        # Reaped as soon as it ends: a zombie still answers `kill -0`, and the script may wait on that.
        threading.Thread(target=proc.wait, daemon=True).start()
        (self.tmp / "conf/test-mssql-proxy.pid").write_text(f"{proc.pid}\n")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", self.port)) == 0:
                    return proc
            time.sleep(0.02)
        raise AssertionError("the stand-in did not open its port")

    def test(self, new_proxy: str, client: str = "") -> subprocess.CompletedProcess[str]:
        """`mssql_remote.sh test`, where a proxy the script starts behaves as `new_proxy` says and the
        client as `client` says (ANSWER, above)."""
        return subprocess.run(
            ["bash", str(self.tmp / "repo/deploy/database/mssql_remote.sh"), "test", "packages/x", "-q"],
            env=self.env(new_proxy, "fly.log") | {"ANSWER": client},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=90,
        )

    def lines(self, name: str) -> list[str]:
        return (self.tmp / name).read_text().splitlines() if (self.tmp / name).exists() else []

    @property
    def fly_calls(self) -> list[str]:
        """What the script asked of fly, without the pids."""
        return [line.split(" ", 1)[1] for line in self.lines("fly.log")]

    @property
    def tests_run(self) -> list[str]:
        return self.lines("tests.log")

    def close(self) -> None:
        for proc in self.started:
            proc.kill()
        for line in [*self.lines("fly.log"), *self.lines("other.log")]:
            # A pid the script has already ended could be another process by now, so only our own stand-in is killed.
            pid = line.split(" ", 1)[0]
            seen = subprocess.run(["ps", "-p", pid, "-o", "args="], capture_output=True, text=True, check=False)
            if str(self.tmp / "bin/fly") in seen.stdout:
                subprocess.run(["kill", "-9", pid], check=False)


@pytest.fixture
def tunnel(tmp_path: Path) -> Iterator[Tunnel]:
    made = Tunnel(tmp_path)
    yield made
    made.close()


def test_a_proxy_that_passes_nothing_on_is_replaced_once_and_the_tests_run(tunnel: Tunnel) -> None:
    """Fails when an open port is taken for a working tunnel: the dead proxy stays and the tests run into it."""
    dead = tunnel.running("silent")
    done = tunnel.test(new_proxy="answers")
    assert dead.poll() is not None, f"the dead proxy still runs; tests run: {tunnel.tests_run}"
    assert tunnel.fly_calls == [f"proxy {tunnel.port}:1433 -a {APP}"]
    assert tunnel.tests_run == [f"test packages/x -q on host.docker.internal,{tunnel.port}"]
    assert done.returncode == 0, done.stderr


def test_a_replacement_that_passes_nothing_on_either_stops_before_the_tests(tunnel: Tunnel) -> None:
    """Fails when the tests run on a dead tunnel, when it is replaced again and again, or when the stop does not say
    which app and port."""
    tunnel.running("silent")
    done = tunnel.test(new_proxy="silent")
    assert tunnel.tests_run == []
    assert tunnel.fly_calls == [f"proxy {tunnel.port}:1433 -a {APP}"]
    assert done.returncode != 0
    assert len(done.stderr.splitlines()) == 1, done.stderr
    assert APP in done.stderr and str(tunnel.port) in done.stderr, done.stderr


def test_a_proxy_that_answers_is_kept(tunnel: Tunnel) -> None:
    """Fails when each run starts its own proxy, which cuts the connections of the runs that share this one."""
    working = tunnel.running("answers")
    done = tunnel.test(new_proxy="answers")
    assert working.poll() is None, "the working proxy was stopped"
    assert tunnel.fly_calls == []
    assert tunnel.tests_run == [f"test packages/x -q on host.docker.internal,{tunnel.port}"]
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(
    ("program", "port_offset"), [("other", 0), ("fly", 1)], ids=["not-fly", "fly-for-another-port"]
)
def test_a_pid_that_is_not_this_ports_proxy_is_never_killed(tunnel: Tunnel, program: str, port_offset: int) -> None:
    """Fails when the number in the pid file is enough to kill a process, or to run the tests through its port."""
    stranger = tunnel.running("silent", program=program, named_port=tunnel.port + port_offset)
    done = tunnel.test(new_proxy="answers")
    assert stranger.poll() is None, "a process that is not this port's proxy was killed"
    assert tunnel.tests_run == []
    assert tunnel.fly_calls == []
    assert done.returncode != 0
    assert len(done.stderr.splitlines()) == 1, done.stderr


@pytest.mark.parametrize(
    ("client", "said"),
    [("down", "Cannot connect to the Docker daemon"), ("login", "Login failed for user 'sa'")],
    ids=["docker-is-down", "password-refused"],
)
def test_a_client_that_proves_nothing_about_the_tunnel_leaves_it_alone(tunnel: Tunnel, client: str, said: str) -> None:
    """Fails when a question that never reached the server, or one the server itself refused, reads as a dead tunnel:
    the proxy other runs use is then stopped. The stop says what the client was told."""
    working = tunnel.running("answers")
    done = tunnel.test(new_proxy="answers", client=client)
    assert working.poll() is None, "the working proxy was stopped"
    assert tunnel.fly_calls == []
    assert tunnel.tests_run == []
    assert done.returncode != 0
    assert said in done.stderr, done.stderr


def test_a_server_that_misses_one_question_keeps_its_proxy(tunnel: Tunnel) -> None:
    """Fails when one missed answer is enough to replace the proxy."""
    working = tunnel.running("answers")
    done = tunnel.test(new_proxy="answers", client="misses")
    assert working.poll() is None, "the working proxy was stopped"
    assert tunnel.fly_calls == []
    assert len(tunnel.tests_run) == 1, done.stderr


def test_a_proxy_another_run_just_started_is_used_and_not_stopped(tunnel: Tunnel) -> None:
    """Fails when the pid is read after the question: two runs that find the same dead proxy then stop each other's."""
    tunnel.running("silent")
    done = tunnel.test(new_proxy="answers", client="swapped")
    theirs = tunnel.lines("other.log")[0].split(" ", 1)[0]
    assert (tunnel.tmp / "conf/test-mssql-proxy.pid").read_text().strip() == theirs
    assert subprocess.run(["kill", "-0", theirs], capture_output=True, check=False).returncode == 0
    assert tunnel.fly_calls == []
    assert len(tunnel.tests_run) == 1, done.stderr


def test_a_stop_says_what_the_client_was_told_last(tunnel: Tunnel) -> None:
    """Fails when the client's error is thrown away: a dead tunnel and a full server then read the same."""
    tunnel.running("silent")
    done = tunnel.test(new_proxy="silent")
    assert "Login timeout expired" in done.stderr, done.stderr
