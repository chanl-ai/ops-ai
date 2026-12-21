"""The result cache: a job whose inputs are the same as in a run that passed does not run again.

The input hash of a job of workspace member M covers every file of M and of each member M depends on
(scripts/dependants.py --hash lists them, tests included), uv.lock, pyproject.toml, and the value of each setting the
job declares. Anything else cannot change the job's result, so a change in one package changes the hash of every member
that depends on it and of no other. The key is `ci-result-<member>-<hash>`: the same key finds the result of an earlier
head of a pull request and of develop's tip.

  python3 scripts/ci_cache.py decide <member dir> --store <dir> [--env NAME ...]   prints `reuse <key>` or `run <key>`
  python3 scripts/ci_cache.py record <key> <conclusion> --store <dir>              stores the result (CI only)

Three ways the cache could replay a wrong pass, each refused here:
  - a job reads a setting it did not declare: its value is not in the hash, so `decide` stops with exit 2 and names the
    file and the setting (found by reading the input set's sources for os.environ and os.getenv with a literal name);
  - a stored failure: only a record whose conclusion is `success` is reused;
  - a result stored from a laptop or a pull request run, whose settings and merge state are not the ones that gate a
    merge: `record` writes only in CI, on a push to develop or in the merge queue. A pull request reads, never writes.

The store is a folder with one JSON file per key. In CI that folder is what the Actions cache restores and saves under
the same key, so a hit is the file existing; a store of our own can replace it behind `Store` (get, put) later.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from dependants import ROOT, input_set  # pyright: ignore[reportMissingImports]

SKIP_DIRS = {"__pycache__", ".venv", "node_modules", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".git"}
# Settings of the machine, not of the job: every runner and laptop has them and no job's result depends on their value.
NOT_SETTINGS = {"HOME", "PATH", "USER", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "PWD", "SHELL", "TERM"}
# A read of a setting by a literal name: os.environ["X"], os.environ.get("X"), environ["X"], os.getenv("X").
ENV_READ = re.compile(r"""(?:os\.)?(?:environ\s*\[\s*|environ\.get\(\s*|getenv\(\s*)["']([A-Za-z_][A-Za-z0-9_]*)["']""")
KEY = re.compile(r"[A-Za-z0-9._-]+")


class UndeclaredSetting(Exception):
    """A job reads a setting that is not in its declared list, so its value is not in the hash."""


class NotCI(Exception):
    """A result was offered for storing outside CI on develop or in the merge queue."""


class Store(Protocol):
    def get(self, key: str) -> dict[str, str] | None: ...

    def put(self, key: str, record: dict[str, str]) -> None: ...


class DirStore:
    """One JSON file per key in a folder. The Actions cache restores and saves the folder under the same key."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def _file(self, key: str) -> Path:
        if not KEY.fullmatch(key):
            raise ValueError(f"not a cache key: {key!r}")
        return self.path / f"{key}.json"

    def get(self, key: str) -> dict[str, str] | None:
        file = self._file(key)
        if not file.is_file():
            return None
        try:
            found = json.loads(file.read_text(encoding="utf-8"))
        except ValueError:
            return None
        return found if isinstance(found, dict) else None

    def put(self, key: str, record: dict[str, str]) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        self._file(key).write_text(json.dumps(record, sort_keys=True), encoding="utf-8")


@dataclass(frozen=True)
class Decision:
    key: str
    reuse: bool


def _files(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    out: list[Path] = []
    for folder, dirs, names in os.walk(path):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        out += [Path(folder) / n for n in sorted(names) if not n.endswith(".pyc")]
    return out


def input_hash(member: str, env_names: list[str], root: Path = ROOT, env: Mapping[str, str] = os.environ) -> str:
    """The hash of everything the job of workspace member directory `member` reads, and of the declared settings."""
    digest = hashlib.sha256()
    for entry in input_set(member, root):
        for file in _files(root / entry):
            digest.update(f"file {file.relative_to(root)}\0".encode())
            digest.update(hashlib.sha256(file.read_bytes()).digest())
    for name in sorted(env_names):
        digest.update(f"env {name}={env.get(name, '<unset>')}\0".encode())
    return digest.hexdigest()


def undeclared_env_reads(member: str, declared: list[str], root: Path = ROOT) -> list[str]:
    """One entry per setting the member's input set reads by a literal name that the job did not declare: its name, the
    first file that reads it and how many more do. Scripts and experiments count too, since a test may run them."""
    allowed = set(declared) | NOT_SETTINGS
    readers: dict[str, list[str]] = {}
    for entry in input_set(member, root):
        for file in _files(root / entry):
            if file.suffix != ".py":
                continue
            text = file.read_text(encoding="utf-8", errors="replace")
            for name in {n for n in ENV_READ.findall(text) if n not in allowed}:
                readers.setdefault(name, []).append(str(file.relative_to(root)))
    return [
        f"{name} (in {files[0]}" + (f" and {len(files) - 1} more)" if len(files) > 1 else ")")
        for name, files in sorted(readers.items())
    ]


def decide(
    member: str, declared: list[str], store: Store, root: Path = ROOT, env: Mapping[str, str] = os.environ
) -> Decision:
    """Whether the job of `member` can reuse a stored green result. Raises UndeclaredSetting rather than replaying."""
    bad = undeclared_env_reads(member, declared, root)
    if bad:
        raise UndeclaredSetting("reads a setting the job does not declare: " + "; ".join(bad))
    key = f"ci-result-{member.strip('/').replace('/', '-')}-{input_hash(member, declared, root, env)}"
    stored = store.get(key)
    return Decision(key, bool(stored) and stored.get("conclusion") == "success")


def may_store(env: Mapping[str, str]) -> bool:
    if env.get("GITHUB_ACTIONS") != "true":
        return False
    event = env.get("GITHUB_EVENT_NAME")
    return event == "merge_group" or (event == "push" and env.get("GITHUB_REF") == "refs/heads/develop")


def record(store: Store, key: str, conclusion: str, env: Mapping[str, str] = os.environ) -> None:
    """Stores a job's conclusion under its key. Refuses outside CI on develop or in the merge queue."""
    if not may_store(env):
        raise NotCI("results are stored only by CI, on a push to develop or in the merge queue")
    store.put(key, {"conclusion": conclusion})


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["decide", "record"])
    ap.add_argument("target", help="decide: the member directory; record: the key")
    ap.add_argument("conclusion", nargs="?", help="record: the job's conclusion")
    ap.add_argument("--store", required=True)
    ap.add_argument("--env", nargs="*", default=[], help="decide: the settings the job declares")
    a = ap.parse_args(argv)
    store = DirStore(a.store)
    if a.command == "record":
        if not a.conclusion:
            sys.exit("usage: ci_cache.py record <key> <conclusion> --store <dir>")
        try:
            record(store, a.target, a.conclusion)
        except NotCI as error:
            print(f"ci_cache: {error}", file=sys.stderr)
            return 1
        return 0
    try:
        decision = decide(a.target, a.env, store)
    except UndeclaredSetting as error:
        print(f"ci_cache: {a.target} {error}", file=sys.stderr)
        return 2
    print(f"{'reuse' if decision.reuse else 'run'} {decision.key}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
