#!/usr/bin/env python3
"""Every ${NAME} that deploy/fly/processes.toml hands a process has a value on the staging machine, checked before the
image build. ops_host.py refuses to start any process while one is unset, so a missing OPS_MODELS_KEY_KB used to show up
only when the machine would not start, after a build of about 10 minutes.

    check_staging_env.py --root <dir> --fly-secrets <file|->

--root holds deploy/fly/processes.toml, fly.toml and env.sh as the deploy will ship them (stg_deploy.sh extracts them
from REF). --fly-secrets is the output of `fly secrets list -a <app> --json`: names and digests, which is all this reads
and all it prints. The machine's environment is built from what reaches it: the Fly secrets (a placeholder per name),
fly.toml [env] (real values, so OPS_ENABLED_SERVICES applies), then the exports env.sh makes, among them the optional
OPS_RISK_LAB_* pair it sets to empty. That environment goes through the host's own reader (ops_host.load), so the check
cannot disagree with the host about what is unset. A name that sits only in a private staging file, not on the app,
does not count: the machine never sees it. Exit 0 when nothing is unset; exit 2 with the host's own message when
something is, or when env.sh fails under the entrypoint's `set -eu`. With --config-dir (the private staging-*.env
files, read for names only) the refusal also says which unset names wait in those files for apps.py to push and which
are in no file.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
EXPORTED = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
ASSIGNED = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=")
# Any non-empty value: the reader only asks whether a name is set, and a secret's value is never read here.
PLACEHOLDER = "x"


def host() -> ModuleType:
    """deploy/host/ops_host.py from the checkout this script lives in, the file the machine runs the host from."""
    path = HERE.parent / "host" / "ops_host.py"
    spec = importlib.util.spec_from_file_location("ops_host", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["ops_host"] = module  # dataclasses look their module up here while the file executes
    spec.loader.exec_module(module)
    return module


def secret_names(listing: str) -> list[str]:
    """The names in `fly secrets list --json`: flyctl spells the key `name` (v0.5) or `Name` (older)."""
    rows = json.loads(listing) or []
    names = (str(row.get("Name") or row.get("name") or "") for row in rows if isinstance(row, dict))
    return [n for n in names if NAME.match(n)]


class EnvShError(Exception):
    """env.sh exits non-zero, which under the entrypoint's `set -eu` stops the machine before the host starts."""


def staged_names(config_dir: Path | None) -> set[str]:
    """The variable names in the private staging files (staging-*.env) that apps.py one-secrets stages. Only the text
    before each `=` is kept, so no value is held, let alone printed."""
    names: set[str] = set()
    for path in sorted(config_dir.glob("staging-*.env")) if config_dir and config_dir.is_dir() else []:
        try:
            lines = path.read_text().splitlines()
        except OSError:
            continue
        names.update(m[1] for line in lines if (m := ASSIGNED.match(line)))
    return names


def machine_environ(root: Path, names: list[str]) -> dict[str, str]:
    fly_env = tomllib.loads((root / "deploy/fly/fly.toml").read_text()).get("env") or {}
    environ = dict.fromkeys(names, PLACEHOLDER)
    environ.update({k: str(v) for k, v in fly_env.items()})
    script = root / "deploy/fly/env.sh"
    if not script.is_file():
        return environ
    # entrypoint.sh runs `set -eu` and then sources env.sh before the host starts, so what it exports is set for the
    # host and a failure in it stops the machine. Its output goes to stderr so it cannot be taken for `env`'s lines.
    sourced = subprocess.run(
        ["sh", "-c", 'set -eu; . "$1" >&2; env', "sh", str(script)],
        env={"PATH": os.environ.get("PATH", os.defpath), **environ},
        capture_output=True,
        text=True,
        check=False,
    )
    if sourced.returncode != 0:
        raise EnvShError(sourced.stderr.strip()[:2000] or f"exit {sourced.returncode}")
    for line in sourced.stdout.splitlines():
        if m := EXPORTED.match(line):
            environ[m[1]] = m[2]
    return environ


def check(root: Path, listing: str) -> tuple[str, tuple[str, ...]]:
    """The host's refusal message for this environment and the names it says are unset; ("", ()) when it would start."""
    ops_host = host()
    environ = machine_environ(root, secret_names(listing))
    try:
        ops_host.load(root / "deploy/fly/processes.toml", environ)
    except ops_host.ConfigError as err:
        return str(err), err.unset
    return "", ()


def explain(unset: tuple[str, ...], staged: set[str] | None, config_dir: Path | None = None) -> list[str]:
    """Where each unset name stands: waiting in a staging file for apps.py to push it, or in no file this run can read.
    With no staging directory to look in (staged is None) nothing can be said, so nothing is. The GitHub deploy job
    writes only the database, admin and roles files, and one-secrets derives the OPS_DATABASE_URL_* names and generates
    the OPS_SVC_KEY_* ones, so the second line names the directory read instead of claiming the value exists nowhere."""
    if staged is None:
        return []
    waiting = [n for n in unset if n in staged]
    absent = [n for n in unset if n not in staged]
    lines = []
    if waiting:
        lines.append(
            "check-staging-env: in the staging files but not on the Fly app, so stage them "
            f"(deploy/fly/staging/apps.py one-secrets; make stg-model-keys for OPS_MODELS_KEY_*): {', '.join(waiting)}"
        )
    if absent:
        lines.append(
            f"check-staging-env: in neither the staging files nor on the Fly app (files read from {config_dir}, which "
            "may lack files held elsewhere; one-secrets derives OPS_DATABASE_URL_* and generates OPS_SVC_KEY_*, so "
            f"those never sit in a file): {', '.join(absent)}"
        )
    return lines


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Names every variable processes.toml needs that the app lacks")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--fly-secrets", required=True, help="a file holding `fly secrets list --json`, or - for stdin")
    parser.add_argument(
        "--config-dir", type=Path, help="the directory holding the private staging-*.env files (names only)"
    )
    args = parser.parse_args(argv)
    listing = sys.stdin.read() if args.fly_secrets == "-" else Path(args.fly_secrets).read_text()
    try:
        problem, unset = check(args.root, listing)
    except json.JSONDecodeError as err:
        print(f"check-staging-env: the Fly secret list is not JSON ({err})", file=sys.stderr)
        return 2
    except EnvShError as err:
        print(
            f"check-staging-env: env.sh fails under the entrypoint's set -eu, so the machine would stop: {err}",
            file=sys.stderr,
        )
        return 2
    if problem:
        print(f"check-staging-env: the host would refuse to start: {problem}", file=sys.stderr)
        lines = explain(unset, staged_names(args.config_dir) if args.config_dir else None, args.config_dir)
        if not lines:
            lines = [
                "check-staging-env: stage the missing secrets (deploy/fly/staging/apps.py one-secrets; "
                "make stg-model-keys for OPS_MODELS_KEY_*), or set a non-secret value in deploy/fly/fly.toml [env]"
            ]
        print("\n".join(lines), file=sys.stderr)
        return 2
    print("check-staging-env: every variable processes.toml names has a value")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
