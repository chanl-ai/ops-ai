"""The page converter opens customers' Word files and decks, so on the Fly machine it runs locked down. One test per
failure mode, each through the seam a deploy uses: the committed process list read by the real host, the entrypoint
script run in a stand-in filesystem, the converter's own health route, and the check run on the live machine.

  1 it is started as root                      -> the host's spawn of the converter entry names an unprivileged account
  2 it inherits the machine's secrets          -> what the host hands the converter holds none of them, listed or not
  3 it can read /data or the risk lab's jobs   -> the entrypoint leaves both folders root-only, whatever mode they had
  4 its health check only finds the port open  -> the host's check fails while LibreOffice cannot convert
  5 the live check misses a root converter, an extra env name, or a readable folder, or prints a secret's value

Only the operating system is replaced (the account database, the spawn call, /proc, chown, soffice). Not covered here:
outbound network (its own card) and the real LibreOffice run, which only `make stg-health` on staging proves."""

from __future__ import annotations

import dataclasses
import grp
import importlib.util
import io
import os
import pathlib
import pwd
import re
import runpy
import socket
import stat
import subprocess
import sys
import time
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROCESSES = ROOT / "deploy/fly/processes.toml"
HOST_SCRIPT = ROOT / "deploy/host/ops_host.py"
SERVER = ROOT / "deploy/images/converter/server.py"
LOCKDOWN_CHECK = ROOT / "deploy/fly/check_converter_lockdown.py"
UNPRIVILEGED_ID = 10001


def load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # the host's dataclasses read their own module while they are defined
    spec.loader.exec_module(module)
    return module


def started_converter(monkeypatch: pytest.MonkeyPatch, machine_env: dict[str, str]) -> tuple[Any, dict[str, Any]]:
    """The real host loads the committed process list and starts the converter's entry on a machine whose environment is
    `machine_env`. Returns the entry and what the host asked the operating system for (Popen's arguments). The image's
    account database and Popen are the only parts replaced: no test run can become another uid."""
    host = load_module("converter_lockdown_ops_host", HOST_SCRIPT)
    environ = {**machine_env, "OPS_ENABLED_SERVICES": "converter"}
    config = host.load(PROCESSES, environ)
    asked: dict[str, Any] = {}

    class RecordingPopen:
        pid = 1

        def __init__(self, args: list[str], **kwargs: Any) -> None:
            asked.update(kwargs, args=args)
            self.stdout = io.BytesIO()

    def getpwnam(name: str) -> pwd.struct_passwd:
        uid = 0 if name == "root" else UNPRIVILEGED_ID
        return pwd.struct_passwd((name, "x", uid, uid, "", f"/home/{name}", "/bin/sh"))

    def getgrnam(name: str) -> grp.struct_group:
        return grp.struct_group((name, "x", 0 if name == "root" else UNPRIVILEGED_ID, []))

    monkeypatch.setattr(pwd, "getpwnam", getpwnam)
    monkeypatch.setattr(grp, "getgrnam", getgrnam)
    monkeypatch.setattr(subprocess, "Popen", RecordingPopen)
    running = host.Host(config, environ)
    running._start(running.running[0])
    return config.processes[0], asked


def test_the_converter_is_started_as_its_own_account_with_no_root_group(monkeypatch: pytest.MonkeyPatch) -> None:
    spec, asked = started_converter(monkeypatch, {})
    user = getattr(spec, "user", None)
    assert user and user not in ("root", "0"), "[process.converter] has no unprivileged user: the host runs it as root"
    # The host cannot start a process as an account the image lacks, so the image creates it, and not as uid 0.
    dockerfile = re.sub(r"\\\n\s*", " ", (ROOT / "deploy/fly/Dockerfile").read_text())
    creates = [
        line
        for line in dockerfile.splitlines()
        if re.search(r"\b(useradd|adduser)\b", line) and re.search(rf"(?<![\w-]){re.escape(user)}(?![\w-])", line)
    ]
    assert creates, f"deploy/fly/Dockerfile creates no account {user!r}"
    assert not re.search(r"(?:--uid|-u)[ =]0(?!\d)", creates[0]), f"the image gives {user!r} uid 0: {creates[0]}"
    # A uid drop alone keeps root's group and root's supplementary groups, which still open root-group files.
    assert asked.get("user") not in (None, 0, "root"), f"the host started the converter with user={asked.get('user')!r}"
    assert asked.get("group") not in (None, 0, "root"), f"the host started it with group={asked.get('group')!r}"
    assert asked.get("extra_groups") == [], f"the host kept root's groups: extra_groups={asked.get('extra_groups')!r}"


def test_the_converter_gets_none_of_the_machines_secrets_even_ones_added_later(monkeypatch: pytest.MonkeyPatch) -> None:
    withheld_today = ("OPS_DATABASE_URL", "OPS_SECRETS_KEY", "OPS_SVC_KEY_FILES", "OPENAI_API_KEY")
    named_by_no_pattern = ("FLY_API_TOKEN", "STRIPE_WEBHOOK_SECRET", "NEXT_MONTHS_VENDOR_TOKEN")
    secrets = (*withheld_today, *named_by_no_pattern)
    _, asked = started_converter(monkeypatch, {name: f"S3CRET-{name}" for name in secrets})
    handed = asked["env"]
    leaked = sorted(name for name, value in handed.items() if name in secrets or "S3CRET" in value)
    assert not leaked, f"the converter starts with the machine's {', '.join(leaked)}"


def test_the_entrypoint_leaves_the_volume_and_the_risk_lab_folder_root_only(tmp_path: Path) -> None:
    # Run for real in a stand-in filesystem: the script's absolute folders are moved under tmp_path, chown (needs root)
    # and python3 (the host it execs last) are stubs that log. Both folders exist at 0755, as they do after a restart.
    machine = tmp_path / "machine"
    text = (ROOT / "deploy/fly/entrypoint.sh").read_text()
    script = tmp_path / "entrypoint.sh"
    script.write_text(re.sub(r"/(?:app/|data|tmp/risk-lab)", lambda m: f"{machine}{m.group(0)}", text))
    (machine / "app/deploy/fly").mkdir(parents=True)
    (machine / "app/deploy/host").mkdir(parents=True)
    (machine / "app/deploy/fly/env.sh").write_text("")
    (machine / "app/deploy/host/ops_host.py").write_text("")
    folders = {"/data": machine / "data", "/tmp/risk-lab": machine / "tmp/risk-lab"}
    for folder in folders.values():
        folder.mkdir(parents=True)
        folder.chmod(0o755)
    bin_dir, log = tmp_path / "bin", tmp_path / "calls.log"
    bin_dir.mkdir()
    for name in ("chown", "python3"):
        (bin_dir / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "$STUB_LOG"\n')
        (bin_dir / name).chmod(0o755)
    run = subprocess.run(
        ["sh", str(script)],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "OPS_DATABASE_URL": "postgresql://u:p@h/d", "STUB_LOG": str(log)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    calls = [line.split() for line in log.read_text().splitlines()]
    for name, folder in folders.items():
        mode = stat.S_IMODE(folder.stat().st_mode)
        assert mode == 0o700, f"{name} is {oct(mode)} after the entrypoint ran; the converter's account can read it"
        chowns = [c for c in calls if c[0] == "chown" and c[-1] == str(folder)]
        assert any(c[-2].split(":")[0] in ("root", "0") for c in chowns), f"the entrypoint never gave {name} to root"
    assert any(c[0] == "python3" and any("ops_host.py" in a for a in c) for c in calls), f"no host started: {calls}"


# soffice stand-ins: one that cannot convert, and one that takes longer than the host's default 5 s check to start, as
# LibreOffice does on a cold machine, then draws the PDF the worker looks for.
BROKEN_SOFFICE = "#!/bin/sh\nexit 1\n"
COLD_SOFFICE = """#!/bin/sh
sleep 6
while [ $# -gt 0 ]; do [ "$1" = --outdir ] && out="$2"; shift; done
printf '%%PDF-1.4 drawn' > "$out/input.pdf"
"""


@contextmanager
def converter_worker(folder: Path, soffice: str) -> Iterator[int]:
    """The worker started as its image starts it (server.py, settings from the environment) with a stand-in soffice."""
    bin_dir = folder / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "soffice").write_text(soffice)
    (bin_dir / "soffice").chmod(0o755)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "PYTHONUNBUFFERED": "1"}
    env.update(OPS_CONVERTER_HOST="127.0.0.1", OPS_CONVERTER_PORT=str(port))
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    proc = subprocess.Popen([sys.executable, str(SERVER)], env=env, **quiet)
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                assert time.monotonic() < deadline, "the converter did not start"
                time.sleep(0.05)
        yield port
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def test_the_hosts_check_of_the_converter_fails_when_libreoffice_cannot_convert(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # `ops_host.py --check` on the machine reads the entry's check URL (else its ready URL, which is only the port).
    # Here the committed entry is checked against a live worker, moved to a free port.
    host = load_module("converter_lockdown_ops_host", HOST_SCRIPT)
    config = host.load(PROCESSES, {"OPS_ENABLED_SERVICES": "converter"})
    entry = config.processes[0]

    def check_on(port: int) -> tuple[int, str]:
        def moved(url: str | None) -> str | None:
            return url and urllib.parse.urlsplit(url)._replace(netloc=f"127.0.0.1:{port}").geturl()

        probe = dataclasses.replace(entry, ready=moved(entry.ready), check=moved(entry.check))
        code = host.check(dataclasses.replace(config, processes=[probe]))
        return code, capsys.readouterr().out

    with converter_worker(tmp_path / "broken", BROKEN_SOFFICE) as port:
        code, out = check_on(port)
        assert code == 1, f"a converter whose LibreOffice cannot convert shows as up:\n{out}"
    with converter_worker(tmp_path / "cold", COLD_SOFFICE) as port:
        code, out = check_on(port)
        assert code == 0, f"a converter whose LibreOffice needs 6 s to start shows as down:\n{out}"


LOCKDOWN_ENTRY = """\
[process.converter]
command = ["/app/.venv/bin/python", "/app/deploy/images/converter/server.py"]
user = "converter"
inherit = []

[process.converter.env]
PATH = "/usr/local/bin:/usr/bin:/bin"
HOME = "/home/converter"
LANG = "C.UTF-8"
OPS_CONVERTER_HOST = "127.0.0.1"
OPS_CONVERTER_PORT = "8780"
"""
OWN_ENV = ("PATH=/usr/local/bin:/usr/bin:/bin", "HOME=/home/converter", "LANG=C.UTF-8")
OWN_ENV += ("OPS_CONVERTER_HOST=127.0.0.1", "OPS_CONVERTER_PORT=8780")
CANARY = "S3CRET-canary-value"


def run_lockdown_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    uid: int,
    environment: tuple[str, ...],
    listings: dict[str, str] | None = None,
) -> tuple[int, str]:
    """`python3 check_converter_lockdown.py <processes.toml>` on a machine whose /proc holds one converter running as
    `uid` with `environment`, and where a listing of each private folder as that account answers as `listings` says
    ("denied" unless named). The replaced parts are the operating system's: /proc, the account database, and the child
    process that tries the listing as another uid."""
    case = tmp_path / f"uid{uid}-{len(environment)}-{len(listings or {})}"
    pid_dir = case / "proc/4242"
    pid_dir.mkdir(parents=True)
    (pid_dir / "cmdline").write_bytes(b"/app/.venv/bin/python\0/app/deploy/images/converter/server.py\0")
    ids = f"{uid}\t{uid}\t{uid}\t{uid}"
    (pid_dir / "status").write_text(f"Name:\tpython\nUid:\t{ids}\nGid:\t{ids}\nGroups:\t\n")
    (pid_dir / "environ").write_bytes("".join(f"{item}\0" for item in environment).encode())
    config = case / "processes.toml"
    config.write_text(LOCKDOWN_ENTRY)

    def redirected(path: pathlib.Path) -> pathlib.Path:
        return pathlib.Path(case / "proc", *path.parts[2:]) if path.parts[:2] == ("/", "proc") else path

    real_glob, real_read_text, real_read_bytes = pathlib.Path.glob, pathlib.Path.read_text, pathlib.Path.read_bytes

    def listing(args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0, stdout=f"{(listings or {}).get(args[-1], 'denied')}\n", stderr="")

    with monkeypatch.context() as patched:
        patched.setattr(pathlib.Path, "glob", lambda self, *a, **k: real_glob(redirected(self), *a, **k))
        patched.setattr(pathlib.Path, "read_text", lambda self, *a, **k: real_read_text(redirected(self), *a, **k))
        patched.setattr(pathlib.Path, "read_bytes", lambda self: real_read_bytes(redirected(self)))
        patched.setattr(pwd, "getpwnam", lambda name: pwd.struct_passwd((name, "x", 10001, 10001, "", "/", "/bin/sh")))
        patched.setattr(subprocess, "run", listing)
        patched.setattr(sys, "argv", [str(LOCKDOWN_CHECK), str(config)])
        with pytest.raises(SystemExit) as stopped:
            runpy.run_path(str(LOCKDOWN_CHECK), run_name="__main__")
    shown = capsys.readouterr()
    return int(stopped.value.code or 0), shown.out + shown.err


def test_the_live_check_fails_a_root_converter_an_extra_env_name_or_a_readable_folder_and_prints_no_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert LOCKDOWN_CHECK.is_file(), "deploy/fly/check_converter_lockdown.py does not exist"

    def check(**case: Any) -> tuple[int, str]:
        return run_lockdown_check(tmp_path, monkeypatch, capsys, **case)

    # The control: a converter locked down as its entry says passes, so the failures below come from what they change.
    code, out = check(uid=UNPRIVILEGED_ID, environment=OWN_ENV)
    assert code == 0 and "ok converter-lockdown" in out, out

    code, out = check(uid=0, environment=OWN_ENV)
    assert code == 1 and "FAIL converter-lockdown" in out, f"a converter running as root passed:\n{out}"
    assert re.search(r"uid 0|root", out), f"the failure does not say the converter runs as root:\n{out}"

    code, out = check(uid=UNPRIVILEGED_ID, environment=(*OWN_ENV, f"OPS_SECRETS_KEY={CANARY}"))
    assert code == 1 and "FAIL converter-lockdown" in out, f"a converter holding an extra env name passed:\n{out}"
    assert "OPS_SECRETS_KEY" in out, f"the failure does not name the env name:\n{out}"
    assert CANARY not in out, "the check printed the value of an environment variable"

    readable = {"/data": "listed", "/tmp/risk-lab": "listed"}
    code, out = check(uid=UNPRIVILEGED_ID, environment=OWN_ENV, listings=readable)
    assert code == 1 and "FAIL converter-lockdown" in out, f"a converter that can list the folders passed:\n{out}"
    assert "/data" in out and "/tmp/risk-lab" in out, f"the failure does not name both folders:\n{out}"
