"""Fails unless the live converter on this machine is locked down as its entry in processes.toml says: it runs as the
account the entry names (never root, no supplementary groups), its environment holds only the names its entry sets, and
that account cannot list /data or the risk lab's work folder. `make stg-health` runs it on the staging machine after
ops_host.py --check, so a deploy that lost the account, the `inherit` list or the folder's mode shows there.

    python3 deploy/fly/check_converter_lockdown.py [processes.toml, default /app/deploy/fly/processes.toml]

Read only. It reads the converter's /proc entries and tries a listing of each private folder as the converter's own uid
and gid in a short child process; it changes nothing. It prints names and numbers, never a value of the environment.
Run it as root (`fly ssh console` does): /proc/<pid>/environ and the change of account need it.
"""

from __future__ import annotations

import fnmatch
import pwd
import re
import subprocess
import sys
import tomllib
from pathlib import Path

# The folders entrypoint.sh makes root-only: the volume, and the risk lab's jobs (the converter shares /tmp with it).
PRIVATE = ("/data", "/tmp/risk-lab")
SECRET_NAME = re.compile(r"KEY|SECRET|TOKEN|PASSWORD|DATABASE|CREDENTIAL|PROXY", re.IGNORECASE)
LIST_AS_ACCOUNT = (
    "import os, sys\n"
    "try:\n"
    "    os.listdir(sys.argv[1])\n"
    "    print('listed')\n"
    "except PermissionError:\n"
    "    print('denied')\n"
    "except OSError as e:\n"
    "    print(type(e).__name__)\n"
)


def _ids(status: str, field: str) -> list[int]:
    for line in status.splitlines():
        if line.startswith(f"{field}:"):
            return [int(p) for p in line.split(":", 1)[1].split()]
    return []


def env_names(environ: bytes) -> set[str]:
    return {item.split(b"=", 1)[0].decode(errors="replace") for item in environ.split(b"\0") if item}


def problems(status: str, environ: bytes, expected_uid: int, allowed: set[str], listings: dict[str, str]) -> list[str]:
    """What is wrong with the converter, from its /proc status text and environment, the names its entry allows and
    what a listing of each private folder did as its account ("denied", "listed", or the error's name)."""
    out: list[str] = []
    uids, gids, groups = _ids(status, "Uid"), _ids(status, "Gid"), _ids(status, "Groups")
    if len(uids) != 4 or set(uids) != {expected_uid}:
        out.append(f"runs as uid {'/'.join(str(u) for u in dict.fromkeys(uids)) or '?'}, not {expected_uid}")
    if not gids or 0 in gids:
        out.append("runs with root's group")
    if groups:
        out.append(f"keeps supplementary groups {' '.join(str(g) for g in groups)}")
    names = env_names(environ)
    out += [f"environment has {n}, which its entry does not set" for n in sorted(names - allowed)]
    out += [
        f"its own environment names {n}, which looks like a secret"
        for n in sorted(names & allowed)
        if SECRET_NAME.search(n)
    ]
    for folder, outcome in listings.items():
        if outcome == "listed":
            out.append(f"can list {folder}")
        elif outcome != "denied":
            out.append(f"could not tell whether it can list {folder} ({outcome})")
    return out


def converter_pid() -> int | None:
    for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            argv = cmdline.read_bytes().split(b"\0")
        except OSError:
            continue
        if b"python" in argv[0] and any(a.endswith(b"converter/server.py") for a in argv[1:3]):
            return int(cmdline.parent.name)
    return None


def listing_as(uid: int, gid: int, folder: str) -> str:
    """Try os.listdir(folder) as uid and gid with no supplementary groups; "denied" when the system refuses it."""
    try:
        run = subprocess.run(
            [sys.executable, "-c", LIST_AS_ACCOUNT, folder],
            user=uid,
            group=gid,
            extra_groups=[],
            cwd="/",
            env={},
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"{type(e).__name__} starting the listing"
    return run.stdout.strip() or f"no answer, exit {run.returncode}"


def main() -> int:
    config = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/deploy/fly/processes.toml")
    entry = tomllib.loads(config.read_text())["process"]["converter"]
    if not entry.get("user"):
        print("FAIL converter-lockdown: the converter's entry in processes.toml names no user")
        return 1
    try:
        expected = pwd.getpwnam(entry["user"]).pw_uid
    except KeyError:
        print(f"FAIL converter-lockdown: the image has no account {entry['user']!r}")
        return 1
    pid = converter_pid()
    if pid is None:
        print("FAIL converter-lockdown: no converter process is running")
        return 1
    proc = Path("/proc") / str(pid)
    status, environ = (proc / "status").read_text(), (proc / "environ").read_bytes()
    allowed = set(entry.get("env", {})) | {
        n for n in env_names(environ) if any(fnmatch.fnmatchcase(n, p) for p in entry.get("inherit", []))
    }
    uids, gids = _ids(status, "Uid"), _ids(status, "Gid")
    listings = {f: listing_as(uids[0], gids[0], f) for f in PRIVATE} if uids and gids and uids[0] != 0 else {}
    found = problems(status, environ, expected, allowed, listings)
    if not listings:
        found.append(
            "not tried: listing /data and the risk lab's folder as the converter's account needs a non-root uid"
        )
    for line in found:
        print(f"FAIL converter-lockdown: {line}")
    if not found:
        closed = " and ".join(PRIVATE)
        print(
            f"ok converter-lockdown: pid {pid} runs as uid {expected}, its environment is its own, {closed} are closed"
        )
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
