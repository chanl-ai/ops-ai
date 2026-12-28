"""The Python packages as an outside developer installs them (scripts/python_packages_check.py), by failure mode: a
wheel that misses a module the command needs; an install without the plugin library that cannot read YAML; a plugin
library that asks for a package only this repository has; a package younger than the repository's limit; a Python
the plugin library allows and nobody tried; one of our two names asked of an index in place of the file built here;
a check that fails on good packages, prints a hash that is not the file's or leaves files behind; and a machine with
no network told anything other than that.

Each check runs the script as a person does, against an index on this machine that offers the packages installed here,
so no test needs a network. That the packages install from the real index is what `make sdk-install-check` shows."""

from __future__ import annotations

import base64
import csv
import functools
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import metadata
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path("scripts/python_packages_check.py")
SDK = Path("sdk/python")
PLUGIN_LIBRARY = Path("packages/ops_plugin_sdk")
PYTHON = f"{sys.version_info.major}.{sys.version_info.minor}"
OUR_NAMES = {"ops-ai", "ops-plugin-sdk"}


@functools.cache
def wheel_of(name: str) -> tuple[str, bytes] | None:
    """A package installed here as the wheel it came from: its file name and bytes. None when it is not installed."""
    try:
        installed = metadata.distribution(name)
    except metadata.PackageNotFoundError:
        return None
    made_by_installing = {"RECORD", "INSTALLER", "REQUESTED", "direct_url.json"}
    kept = [
        f
        for f in installed.files or []
        if f.name not in made_by_installing and f.suffix != ".pyc" and f.parts[0] != ".."
    ]
    [info] = {f.parts[0] for f in kept if f.parts[0].endswith(".dist-info")}
    tags = [
        line.split()[1].split("-") for line in (installed.read_text("WHEEL") or "").splitlines() if line[:4] == "Tag:"
    ]
    record, out = io.StringIO(), io.BytesIO()
    rows = csv.writer(record, lineterminator="\n")
    with zipfile.ZipFile(out, "w") as archive:
        for file in kept:
            content = Path(str(file.locate())).read_bytes()
            archive.writestr(file.as_posix(), content)
            digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=").decode()
            rows.writerow([file.as_posix(), f"sha256={digest}", len(content)])
        rows.writerow([f"{info}/RECORD", "", ""])
        archive.writestr(f"{info}/RECORD", record.getvalue())
    tag = "-".join(".".join(dict.fromkeys(part)) for part in zip(*tags, strict=True))
    return f"{info.removesuffix('.dist-info')}-{tag}.whl", out.getvalue()


class Index:
    """A package index on this machine. `asked` is every name it was asked for; a package in `young` was uploaded now,
    every other one long ago."""

    def __init__(self, port: int) -> None:
        self.url = f"http://127.0.0.1:{port}/simple"
        self.asked: set[str] = set()
        self.young: set[str] = set()

    def page(self, name: str) -> bytes | None:
        self.asked.add(name)
        if name in OUR_NAMES or not (wheel := wheel_of(name)):
            return None
        uploaded = datetime.now(UTC).isoformat() if name in self.young else "2020-01-01T00:00:00Z"
        file = {
            "filename": wheel[0],
            "url": f"/files/{name}/{wheel[0]}",
            "hashes": {"sha256": hashlib.sha256(wheel[1]).hexdigest()},
            "upload-time": uploaded,
        }
        return json.dumps({"meta": {"api-version": "1.1"}, "name": name, "files": [file]}).encode()


@pytest.fixture
def index() -> Iterator[Index]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            _, kind, name, *_ = [*self.path.split("/"), "", ""]
            wheel = wheel_of(name) if kind == "files" else None
            body = wheel[1] if wheel else served.page(name) if kind == "simple" else None
            self.send_response(200 if body is not None else 404)
            json_type, file_type = "application/vnd.pypi.simple.v1+json", "application/octet-stream"
            self.send_header("Content-Type", json_type if kind == "simple" else file_type)
            self.send_header("Content-Length", str(len(body or b"")))
            self.end_headers()
            if self.command == "GET":
                self.wfile.write(body or b"")

        def do_HEAD(self) -> None:
            self.do_GET()

        def log_message(self, format: str, *args: Any) -> None:
            """Nothing: the output is the script's."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    served = Index(server.server_port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield served
    server.shutdown()
    server.server_close()


def copied_tree(tmp_path: Path) -> Path:
    """The script and the two packages in a folder of their own, for a test to break one thing in."""
    tree = tmp_path / "tree"
    (tree / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / SCRIPT, tree / SCRIPT)
    for package in (SDK, PLUGIN_LIBRARY):
        shutil.copytree(ROOT / package, tree / package, ignore=shutil.ignore_patterns("__pycache__", ".*_cache"))
    # The age limits of the repository's packages, without the workspace, whose other members are not copied.
    limits = [line for line in (ROOT / "pyproject.toml").read_text().splitlines() if line.startswith("exclude-newer")]
    (tree / "pyproject.toml").write_text("\n".join(["[tool.uv]", *limits, ""]))
    return tree


def edit(path: Path, pattern: str, replacement: str) -> None:
    text, count = re.subn(pattern, replacement, path.read_text(), count=1, flags=re.MULTILINE)
    assert count == 1, f"{path} has no line matching {pattern}"
    path.write_text(text)


def check(root: Path, tmp_path: Path, index_url: str, **env: str) -> subprocess.CompletedProcess[str]:
    """The script of `root` on this Python, against that index alone, with a TMPDIR of its own that must be empty again
    afterwards."""
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    done = subprocess.run(
        [sys.executable, str(root / SCRIPT), "--pythons", PYTHON],
        cwd=tmp_path,
        env=os.environ
        | {
            "TMPDIR": str(scratch),
            "UV_DEFAULT_INDEX": index_url,
            "UV_INDEX": "",
            "UV_CACHE_DIR": str(tmp_path / "cache"),
            "UV_HTTP_RETRIES": "0",
            "NO_PROXY": "127.0.0.1",
        }
        | env,
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    assert list(scratch.iterdir()) == [], f"left in TMPDIR\n{done.stdout}{done.stderr}"
    return done


def reason(done: subprocess.CompletedProcess[str]) -> str:
    """The one line a failed check ends with."""
    lines = [line for line in done.stderr.splitlines() if line.startswith("python-packages:")]
    assert (done.returncode, len(lines)) == (1, 1), f"exit {done.returncode}\n{done.stdout}{done.stderr}"
    return lines[0]


def test_a_wheel_without_a_module_the_command_needs_is_refused_by_the_modules_name(
    tmp_path: Path, index: Index
) -> None:
    tree = copied_tree(tmp_path)
    # `import ops_ai` still works without this one; only the installed command misses it.
    edit(tree / SDK / "pyproject.toml", r"^(packages = .*)$", r'\1\nexclude = ["src/ops_ai/_cli/risk.py"]')
    assert "ops_ai._cli.risk" in reason(check(tree, tmp_path, index.url))


def test_a_command_line_that_reads_yaml_only_with_the_plugin_library_is_refused(tmp_path: Path, index: Index) -> None:
    tree = copied_tree(tmp_path)
    # The plugin library needs PyYAML too, so an install of both would hide it.
    edit(tree / SDK / "pyproject.toml", r'^(dependencies = .*)"pyyaml>=6", ', r"\1")
    assert "YAML" in reason(check(tree, tmp_path, index.url))


def test_a_plugin_library_that_needs_a_package_on_no_index_is_refused_by_that_packages_name(
    tmp_path: Path, index: Index
) -> None:
    tree = copied_tree(tmp_path)
    # Asked for by a file that is not there, never by name, so no index is asked for it.
    missing = (tmp_path / "ops_only_in_this_tree-1-py3-none-any.whl").as_uri()
    edit(
        tree / PLUGIN_LIBRARY / "pyproject.toml",
        r"^dependencies = \[",
        f'dependencies = ["ops-only-in-this-tree @ {missing}", ',
    )
    with (tree / PLUGIN_LIBRARY / "pyproject.toml").open("a") as settings:
        settings.write("\n[tool.hatch.metadata]\nallow-direct-references = true\n")
    assert "ops_only_in_this_tree" in reason(check(tree, tmp_path, index.url))


def test_a_plugin_library_open_to_a_python_nobody_tried_is_refused_by_that_version(
    tmp_path: Path, index: Index
) -> None:
    tree = copied_tree(tmp_path)
    edit(tree / PLUGIN_LIBRARY / "pyproject.toml", r"^requires-python = .*$", 'requires-python = ">=3.11"')
    assert "3.14" in reason(check(tree, tmp_path, index.url))


def test_a_package_younger_than_the_repositorys_limit_is_not_installed(tmp_path: Path, index: Index) -> None:
    # Only what the installed packages need: the two builds do not ask for it.
    index.young = {"httpx"}
    said = reason(check(ROOT, tmp_path, index.url))
    assert "httpx" in said and "httpx" in index.asked, said


def package_files() -> set[Path]:
    """Every file of the two packages and of the folder `uv build` writes to by default. Bytecode of the source is
    left out: any other test that imports a package writes it."""
    found = {p for folder in (SDK, PLUGIN_LIBRARY, Path("dist")) for p in (ROOT / folder).rglob("*") if p.is_file()}
    return {p for p in found if not ("src" in p.parts and "__pycache__" in p.parts)}


def wheel_hashes(output: str) -> dict[str, str]:
    """Wheel file name to the sha256 printed on its line."""
    found: dict[str, str] = {}
    for line in output.splitlines():
        name, digest = re.search(r"[\w.-]+\.whl", line), re.search(r"\b[0-9a-f]{64}\b", line)
        if name and digest:
            found[name.group()] = digest.group()
    return found


def test_the_real_packages_pass_twice_with_the_same_hashes_and_ask_for_neither_of_our_names(
    tmp_path: Path, index: Index
) -> None:
    before = package_files()
    runs = [check(ROOT, tmp_path, index.url) for _ in range(2)]
    for done in runs:
        assert done.returncode == 0, done.stdout + done.stderr
        assert done.stdout.splitlines()[-1].startswith("python-packages: ok")
    assert package_files() == before, "the check wrote into the repository"
    # The check is of the files built here, so it asks an index for what they need and never for them.
    assert "httpx" in index.asked and not index.asked & OUR_NAMES, index.asked

    built: dict[str, str] = {}
    for package in (SDK, PLUGIN_LIBRARY):
        out = tmp_path / package.name
        subprocess.run(
            ["uv", "build", "--quiet", "--out-dir", str(out), str(package)],
            cwd=ROOT,
            env=os.environ | {"UV_DEFAULT_INDEX": index.url, "UV_INDEX": "", "UV_CACHE_DIR": str(tmp_path / "cache")},
            check=True,
        )
        built |= {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in out.glob("*.whl")}
    assert len(built) == 2
    assert [wheel_hashes(done.stdout) for done in runs] == [built, built]


def test_no_network_is_said_in_those_words(tmp_path: Path) -> None:
    # A port held but never listened on refuses every connection, and no other program can take it meanwhile.
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        done = check(copied_tree(tmp_path), tmp_path, f"http://127.0.0.1:{held.getsockname()[1]}/simple")
    assert "no network" in reason(done)
    assert "Traceback" not in done.stdout + done.stderr
