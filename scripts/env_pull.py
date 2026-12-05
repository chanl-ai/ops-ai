"""Writes each FILE_<NAME> secret of a secrets-manager config to its file under $OPS_STAGING_CONFIG (default
~/.config/ops-ai), mode 600: `make env-pull SECRETS_PROJECT=<project> [CONFIG=stg|dev]`. Optional: the scripts read the
same files whether a person copied them from a `.example` template or pulled them here.

A file's secret is its name upper-cased with `-` and `.` turned into `_`, prefixed FILE_ (staging-roles.env is
FILE_STAGING_ROLES_ENV). Back again: the last `_` part is the extension when it is a known one (env, txt, json, pem,
yaml, yml), and every other `_` is `-`. A file whose name has an underscore of its own is not pullable by this rule.
The secrets manager is whatever `OPS_SECRETS_CMD` runs: a command template, with `{project}` and `{config}`, that
prints the config's secrets as one JSON object of name to value; nothing in this repository names a vendor. No value
is printed; each line names a file and says written or unchanged. A name that would leave the folder is refused. The
project name is never defaulted here.

    python3 scripts/env_pull.py --project <name> [--config stg] [--dest DIR]
    python3 scripts/env_pull.py --self-test
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

EXTENSIONS = ("env", "txt", "json", "pem", "yaml", "yml")
PREFIX = "FILE_"


def file_name(secret: str) -> str | None:
    """The file a FILE_<NAME> secret is written to, or None for a secret that is not a file or names no safe file."""
    if not secret.startswith(PREFIX) or len(secret) == len(PREFIX):
        return None
    parts = secret[len(PREFIX) :].lower().split("_")
    ext = parts.pop() if len(parts) > 1 and parts[-1] in EXTENSIONS else None
    name = "-".join(p for p in parts if p) + (f".{ext}" if ext else "")
    return name if name and "/" not in name and not name.startswith(".") else None


def write_private(path: Path, value: str) -> bool:
    """Writes `value` with mode 600 from the first byte; False when the file already holds exactly it. A manager may
    return a value without its last newline, so a file ends with one again, as the `.example` templates do."""
    value = value if value.endswith("\n") else value + "\n"
    if path.is_file() and path.read_text() == value:
        path.chmod(0o600)
        return False
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(value)
    path.chmod(0o600)
    return True


def pull(secrets: dict[str, str], dest: Path) -> list[str]:
    dest.mkdir(parents=True, exist_ok=True)
    lines = []
    for key in sorted(secrets):
        name = file_name(key)
        if name is None:
            if key.startswith(PREFIX):
                lines.append(f"skipped {key}: names no file this rule can write")
            continue
        lines.append(f"{'written' if write_private(dest / name, secrets[key]) else 'unchanged'} {name}")
    return lines


def manager_secrets(project: str, config: str) -> dict[str, str]:
    template = os.environ.get("OPS_SECRETS_CMD", "")
    if not template:
        raise SystemExit(
            "env-pull: OPS_SECRETS_CMD is not set (a command that prints a config's secrets as JSON); optional step"
        )
    if not project:
        raise SystemExit("env-pull: name the project, make env-pull SECRETS_PROJECT=<project> [CONFIG=stg|dev]")
    argv = [part.format(project=project, config=config) for part in shlex.split(template)]
    if shutil.which(argv[0]) is None:
        raise SystemExit(f"env-pull: {argv[0]} is not installed; copy the .example templates instead (optional step)")
    done = subprocess.run(argv, capture_output=True, text=True, check=False)
    if done.returncode:
        # The tool's own message names the problem (login, project, config); it carries no secret value.
        raise SystemExit(
            f"env-pull: the secrets command could not read {project}/{config}: {done.stderr.strip()[:300]}"
        )
    return {k: v for k, v in json.loads(done.stdout).items() if isinstance(v, str)}


def self_test() -> int:
    failed = 0

    def check(name: str, ok: bool) -> None:
        nonlocal failed
        print(("PASS " if ok else "FAIL ") + name)
        failed += not ok

    check("staging-roles.env", file_name("FILE_STAGING_ROLES_ENV") == "staging-roles.env")
    check("github.env", file_name("FILE_GITHUB_ENV") == "github.env")
    check("a secret that is not a file", file_name("OPENAI_API_KEY") is None)
    check("a bare prefix", file_name("FILE_") is None)
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "conf"
        out = pull({"FILE_GITHUB_ENV": "A=1\n", "OTHER": "x"}, dest)
        check("a file is written", out == ["written github.env"] and (dest / "github.env").read_text() == "A=1\n")
        check("mode 600", (dest / "github.env").stat().st_mode & 0o777 == 0o600)
        check("a second pull changes nothing", pull({"FILE_GITHUB_ENV": "A=1\n"}, dest) == ["unchanged github.env"])
        check("a changed value is rewritten", pull({"FILE_GITHUB_ENV": "A=2\n"}, dest) == ["written github.env"])
        same = pull({"FILE_GITHUB_ENV": "A=2"}, dest)
        check("a value without a final newline gets one", same == ["unchanged github.env"])
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", default="")
    ap.add_argument("--config", default="stg")
    ap.add_argument("--dest", default="")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    dest = Path(args.dest or os.environ.get("OPS_STAGING_CONFIG") or Path.home() / ".config" / "ops-ai")
    for line in pull(manager_secrets(args.project, args.config), dest):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
