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
something is.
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


def machine_environ(root: Path, names: list[str]) -> dict[str, str]:
    fly_env = tomllib.loads((root / "deploy/fly/fly.toml").read_text()).get("env") or {}
    environ = dict.fromkeys(names, PLACEHOLDER)
    environ.update({k: str(v) for k, v in fly_env.items()})
    script = root / "deploy/fly/env.sh"
    if not script.is_file():
        return environ
    # entrypoint.sh sources env.sh before the host starts, so what it exports is set for the host.
    sourced = subprocess.run(
        ["sh", "-c", '. "$1" >/dev/null 2>&1; env', "sh", str(script)],
        env={"PATH": os.environ.get("PATH", os.defpath), **environ},
        capture_output=True,
        text=True,
        check=False,
    )
    for line in sourced.stdout.splitlines():
        if m := EXPORTED.match(line):
            environ[m[1]] = m[2]
    return environ


def check(root: Path, listing: str) -> str:
    """The host's refusal message for this environment, or an empty string when it would start."""
    ops_host = host()
    environ = machine_environ(root, secret_names(listing))
    try:
        ops_host.load(root / "deploy/fly/processes.toml", environ)
    except ops_host.ConfigError as err:
        return str(err)
    return ""


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Names every variable processes.toml needs that the app lacks")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--fly-secrets", required=True, help="a file holding `fly secrets list --json`, or - for stdin")
    args = parser.parse_args(argv)
    listing = sys.stdin.read() if args.fly_secrets == "-" else Path(args.fly_secrets).read_text()
    try:
        problem = check(args.root, listing)
    except json.JSONDecodeError as err:
        print(f"check-staging-env: the Fly secret list is not JSON ({err})", file=sys.stderr)
        return 2
    if problem:
        print(f"check-staging-env: the host would refuse to start: {problem}", file=sys.stderr)
        print(
            "check-staging-env: stage the missing secrets (deploy/fly/staging/apps.py one-secrets; "
            "make stg-model-keys for OPS_MODELS_KEY_*), or set a non-secret value in deploy/fly/fly.toml [env]",
            file=sys.stderr,
        )
        return 2
    print("check-staging-env: every variable processes.toml names has a value")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
