#!/usr/bin/env python3
"""Builds the Python packages and uses them as an outside developer would: `make sdk-install-check`.

    python3 scripts/python_packages_check.py [--pythons "3.11 3.12 3.13"]

Builds `ops-ai` (sdk/python) and the plugin library `ops-plugin-sdk` (packages/ops_plugin_sdk), then per Python makes
an empty environment in a temporary folder outside the repository and installs the two built wheels there by file.
Every other package comes from the index uv is set up for, no younger than the repository's own limit. `ops-ai` goes
in alone first and must read a YAML file. In that environment it then runs the `opsai` command, sends one command to
an address where nothing answers, imports both libraries, checks and loads a small plugin written there and runs the
plugin library's own tests. The plugin library and the `plugin` extra must allow exactly PYTHONS.

A Python named in --pythons must be on this machine; without the option those that are missing are named and left out.
Exit 0 with `python-packages: ok`, or 1 with one line saying what failed."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import FrameType

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "sdk" / "python"
PLUGIN_LIBRARY = ROOT / "packages" / "ops_plugin_sdk"
PYTHONS = ("3.11", "3.12", "3.13")
# The plugin library's tests need these beside what it installs; botocore signs the requests to an S3 store.
TEST_PACKAGES = ("pytest", "botocore")
# What uv prints when the index cannot be reached, as against an index that answers without the package.
NO_NETWORK = re.compile(r"error sending request|dns error|failed to lookup address|tcp connect error|timed out", re.I)
# Settings that point a command at this repository's environment or a person's sign-in, and `CI`, which makes the plugin
# library's S3 tests demand a store.
LEFT_OUT = re.compile(r"^(OPS_.*|PYTHON.*|VIRTUAL_ENV|CI|UV_(PROJECT|NO_SYNC|FROZEN|LOCKED|FIND_LINKS|PYTHON).*)$")

PLUGIN_FILES = {
    "plugin.yaml": """\
schema: ops-ai/plugin@2
id: hello.desk
title: Hello Desk
version: 0.1.0
sdk: "1"
connection:
  kinds: [api_key]
  sign_in: [team]
  api_key: { placement: header, name: X-Api-Key }
settings:
  base_url: { type: string }
egress: ["{base_url}"]
endpoint: "{base_url}"
tools:
  - name: get_case
    access: read
    input: { id: { type: string } }
    request: { method: GET, path: "/cases/{id}" }
  - name: greet
    access: read
    function: hello_desk.tools:greet
    input: { who: { type: string } }
""",
    "__init__.py": "from ops_plugin_sdk import Plugin\n\nplugin = Plugin.beside(__file__)\n",
    "tools.py": """\
from ops_plugin_sdk import tool


@tool(access="read")
def greet(ctx, who):
    return {"text": f"Hello {who}"}
""",
}
IMPORTS = """\
import sys
import ops_ai, ops_plugin_sdk
for module in (ops_ai, ops_plugin_sdk):
    assert module.__file__.startswith(sys.prefix), f"{module.__file__} is not the installed package"
"""
LOAD = """\
import sys
from ops_plugin_sdk.loader import discover
[found] = discover([], [sys.argv[1]])
sys.exit(found.error or 0)
"""
# Prints each minor version the installed library or the extra allows; packaging is there because pytest needs it.
ALLOWED = """\
from importlib.metadata import metadata
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
minors = [f"3.{n}" for n in range(8, 30)]
library, sdk = (SpecifierSet(metadata(name)["Requires-Python"] or "") for name in ("ops-plugin-sdk", "ops-ai"))
extra = [Requirement(r) for r in metadata("ops-ai").get_all("Requires-Dist") if r.startswith("ops-plugin-sdk")]
def asks_for_it(minor):
    known = {"python_version": minor, "python_full_version": minor + ".99", "extra": "plugin"}
    return sdk.contains(minor + ".99") and any(r.marker.evaluate(known) for r in extra)
print("ops-plugin-sdk", *[m for m in minors if library.contains(m + ".99")])
print("ops-ai[plugin]", *filter(asks_for_it, minors))
"""


class Failed(Exception):
    """One line for a person: what did not work."""


def environment(**more: str) -> dict[str, str]:
    kept = {k: v for k, v in os.environ.items() if not LEFT_OUT.match(k)}
    return kept | {"PYTHONDONTWRITEBYTECODE": "1", "UV_PYTHON_DOWNLOADS": "never"} | more


def run(what: str, *cmd: str | Path, cwd: Path, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(
        [str(c) for c in cmd], cwd=cwd, env=env or environment(), capture_output=True, text=True, check=False
    )
    if done.returncode:
        raise Failed(f"{what}: {why(done.stdout + done.stderr)}")
    return done.stdout


def why(output: str) -> str:
    """The lines of a failure on one line; of a stack trace only the error, which names the missing module."""
    if cmd_error := re.search(r"^Traceback .*", output, re.M | re.S):
        output = cmd_error.group().strip().splitlines()[-1]
    said = " ".join(re.sub(r"^\W+", "", line) for line in output.splitlines() if line.strip())
    return said[-1500:] or "it failed and printed nothing"


def uv(what: str, *args: str | Path, cwd: Path) -> str:
    # --refresh asks the index again, so a machine with no network says so even when its cache could answer.
    try:
        return run(what, "uv", *args, "--refresh", cwd=cwd)
    except Failed as failed:
        if NO_NETWORK.search(str(failed)):
            raise Failed(f"no network: the package index did not answer. {failed}") from None
        raise


def age_limits() -> list[str]:
    """The repository's limits on how new a package may be, which uv reads only when it runs inside the repository."""
    settings = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"]
    each = settings.get("exclude-newer-package", {})
    named = [arg for name, date in each.items() for arg in ("--exclude-newer-package", f"{name}={date}")]
    return ["--exclude-newer", settings["exclude-newer"], *named]


def install(what: str, python: Path, *packages: str, cwd: Path) -> None:
    uv(what, "pip", "install", "--python", python, *age_limits(), *packages, cwd=cwd)


def build(package: Path, out: Path) -> Path:
    # From the repository root, whose uv settings decide the build's own packages.
    uv(f"building {package.relative_to(ROOT)}", "build", "--out-dir", out, package.relative_to(ROOT), cwd=ROOT)
    [wheel] = out.glob("*.whl")
    return wheel


def interpreter(version: str, cwd: Path) -> str | None:
    found = subprocess.run(
        ["uv", "python", "find", "--no-project", version],
        cwd=cwd,
        env=environment(),
        capture_output=True,
        text=True,
        check=False,
    )
    return found.stdout.strip() or None


def no_answer(opsai: Path, home: Path) -> None:
    """One command against a port that is held but never listened on, so nothing can answer there."""
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        address = f"http://127.0.0.1:{held.getsockname()[1]}"
        done = subprocess.run(
            [str(opsai), "agents", "list", "--base-url", address],
            cwd=home,
            env=environment(HOME=str(home), OPS_API_KEY="not-a-key", NO_PROXY="127.0.0.1"),
            capture_output=True,
            text=True,
            check=False,
        )
    said = done.stdout + done.stderr
    if done.returncode == 0 or "Traceback" in said or f"Could not reach {address}" not in said:
        raise Failed(f"opsai against an address where nothing answers exits {done.returncode} and says: {why(said)}")


def allowed_pythons(python: Path, cwd: Path) -> None:
    for line in run("reading which Pythons are allowed", python, "-c", ALLOWED, cwd=cwd).splitlines():
        name, *minors = line.split()
        for minor in minors:
            if minor not in PYTHONS:
                raise Failed(f"{name} allows Python {minor}, which this check never runs; it runs {', '.join(PYTHONS)}")
        for minor in PYTHONS:
            if minor not in minors:
                raise Failed(f"{name} does not allow Python {minor}")


def use(version: str, base: str, wheels: list[Path], folder: Path) -> str:
    """Installs and uses both wheels on one Python; returns the line to print."""
    folder.mkdir()
    venv = folder / "venv"
    run("making an environment", "uv", "venv", "--no-project", "--python", base, venv, cwd=folder)
    python, opsai = venv / "bin" / "python", venv / "bin" / "opsai"
    sdk, library = wheels
    home = environment(HOME=str(folder))
    install("installing the ops-ai wheel alone", python, f"ops-ai @ {sdk.as_uri()}", cwd=folder)
    # Before the plugin library is there, which brings PyYAML of its own.
    (folder / "workflow.yaml").write_text("name: Hello Desk\n")
    read = run(
        "reading a YAML file", opsai, *["workflows", "convert", "workflow.yaml", "--to", "json"], cwd=folder, env=home
    )
    if '"Hello Desk"' not in read:
        raise Failed(f"opsai reads a YAML file as {read!r}")

    # Both by file, so neither is looked up by its name.
    ours = [f"ops-ai[plugin] @ {sdk.as_uri()}", f"ops-plugin-sdk @ {library.as_uri()}"]
    install("installing the built wheels", python, *ours, cwd=folder)
    said = run("opsai --version", opsai, "--version", cwd=folder, env=home).strip()
    if said != f"ops-ai {sdk.name.split('-')[1]}":
        raise Failed(f"opsai --version says {said!r}, and the wheel is {sdk.name}")
    if not run("opsai --help", opsai, "--help", cwd=folder, env=home).startswith("usage: opsai"):
        raise Failed("opsai --help does not print its usage")
    no_answer(opsai, folder)
    run("importing both libraries", python, "-c", IMPORTS, cwd=folder)

    plugin = folder / "hello_desk"
    plugin.mkdir()
    for name, text in PLUGIN_FILES.items():
        (plugin / name).write_text(text)
    run("opsai plugin validate", opsai, "plugin", "validate", plugin, cwd=folder, env=home)
    run("loading a plugin", python, "-c", LOAD, plugin, cwd=folder)

    install("installing the test packages", python, *TEST_PACKAGES, cwd=folder)
    allowed_pythons(python, folder)
    # /dev/null as the settings file: the repository's own would put its source folders on the path.
    pytest = ["-m", "pytest", "-c", "/dev/null", "--rootdir", folder, "-p", "no:cacheprovider", "-q", "--tb=line"]
    tests = run(
        "the plugin library's tests",
        python,
        *pytest,
        PLUGIN_LIBRARY / "tests",
        cwd=folder,
        env=environment(TMPDIR=str(folder)),
    )
    return f"Python {version}: installed, commands and a plugin work, plugin library tests {tests.splitlines()[-1]}"


def check(asked: list[str], temp: Path) -> None:
    if not shutil.which("uv"):
        raise Failed("uv is not installed; see https://docs.astral.sh/uv/")
    found = {v: interpreter(v, temp) for v in asked or PYTHONS}
    missing = [v for v, path in found.items() if not path]
    if missing and (asked or len(missing) == len(found)):
        raise Failed(f"Python {', '.join(missing)} is not on this machine")

    with ThreadPoolExecutor() as pool:
        wheels = list(pool.map(build, (SDK, PLUGIN_LIBRARY), (temp / "sdk", temp / "plugin")))
        for wheel in wheels:
            print(f"built {wheel.name} sha256 {hashlib.sha256(wheel.read_bytes()).hexdigest()}", flush=True)
        here = {v: path for v, path in found.items() if path}
        runs = {v: pool.submit(use, v, path, wheels, temp / v) for v, path in here.items()}
        for version, result in runs.items():
            try:
                print(result.result(), flush=True)
            except Failed as failed:
                raise Failed(f"on Python {version}, {failed}") from None
    left_out = f"; not tried, not on this machine: {', '.join(missing)}" if missing else ""
    print(f"python-packages: ok on Python {', '.join(here)}{left_out}")


def stopped(signum: int, _frame: FrameType | None) -> None:
    sys.exit(128 + signum)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pythons", default="", help="every one must be on this machine (default: those that are)")
    ns = parser.parse_args()
    # A stopped run removes its folder too.
    signal.signal(signal.SIGTERM, stopped)
    with tempfile.TemporaryDirectory(prefix="ops-packages-") as temp:
        try:
            check(ns.pythons.split(), Path(temp).resolve())
        except Failed as failed:
            sys.stderr.write(f"python-packages: {failed}\n")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
