"""The result cache: a job whose inputs are the same as in a run that passed does not run again.

The input hash of a job covers every file of each workspace member it tests and of each member those depend on
(scripts/dependants.py --hash lists them, tests included), uv.lock, pyproject.toml, the files that say how a job runs
(RECIPE: ci.yml, the setup action, the make files, the scripts) and the value of each setting the job declares in
config/ci-cache-settings.json. Anything else cannot change the job's result, so a change in one package changes the hash
of every job that depends on it and of no other. The key is `ci-result-<job>-<hash>`, where the job names the part of a
service it runs, so the checks and each test shard of one service keep separate results.

  python3 scripts/ci_cache.py jobs '<the plan's service_jobs>'    prints service_jobs=, cache_keys=, reused=
  python3 scripts/ci_cache.py check                                fails when a service reads an undeclared setting
  python3 scripts/ci_cache.py decide <member dir> --store <dir>    prints `reuse <key>` or `run <key>` (--env NAME ...)
  python3 scripts/ci_cache.py record <key> <conclusion> --store <dir>   stores a green result (CI only)

Ways the cache could replay a wrong pass, each refused here:
  - a job reads a setting it did not declare: its value is not in the hash, so the job runs with no key (`jobs`), or
    `decide` stops with exit 2, naming the file and the setting (found by reading the input set's sources for
    os.environ and os.getenv with a literal name);
  - a stored failure: only `success` is ever stored, so a red result can neither replay nor, since an Actions cache key
    cannot be written twice, keep the green one for the same inputs from being stored;
  - a result stored from a laptop or a pull request run, whose settings and merge state are not the ones that gate a
    merge: `record` writes only in CI, on a push to develop or in the merge queue;
  - a result read from where it was not made by a gate: a pull request reads only entries made on refs/heads/develop;
    a push to develop and the merge queue read those and the queue's (refs/heads/gh-readonly-queue/develop/...), since
    the queue ran the same tree; a push to a release branch and a [ci full] pull request read nothing. A pull request
    never stores one.

The store is a folder with one JSON file per key. In CI that folder is what actions/cache/save stores under the same
key. A run finds a result by asking the Actions cache list for that key (ActionsCacheStore), which shows entries of
every ref, so a hit is the entry existing and no restore, with its ref rules, is needed. A store of our own can replace
both behind `Store` (get, put) later.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from dependants import ROOT, input_set, members  # pyright: ignore[reportMissingImports]

SKIP_DIRS = {"__pycache__", ".venv", "node_modules", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".git"}
# What says how a job runs, outside the member it tests: the workflow (its settings and containers), the setup action,
# the make files a job calls (a change to the Makefiles or make/ runs the full suite, scripts/verify-changed.sh) and the
# scripts and import contracts the checks read.
RECIPE = (".github/workflows/ci.yml", ".github/actions/setup", "Makefile", "make", ".importlinter", "scripts")
SETTINGS_FILE = ROOT / "config" / "ci-cache-settings.json"
DEVELOP = "refs/heads/develop"
QUEUE_REF = "refs/heads/gh-readonly-queue/develop/"
# Settings of the machine, not of the job: every runner and laptop has them and no job's result depends on their value.
NOT_SETTINGS = {"HOME", "PATH", "USER", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "PWD", "SHELL", "TERM"}
# A read of a setting by a literal name: os.environ["X"], os.environ.get("X"), environ["X"], os.getenv("X").
ENV_READ = re.compile(r"""(?:os\.)?(?:environ\s*\[\s*|environ\.get\(\s*|getenv\(\s*)["']([A-Za-z_][A-Za-z0-9_]*)["']""")
KEY = re.compile(r"[A-Za-z0-9._-]+")


class UndeclaredSetting(Exception):
    """A job reads a setting that is not in its declared list, so its value is not in the hash."""


class NotCI(Exception):
    """A result was offered for storing outside CI on develop or in the merge queue, or to a store that only reads."""


class NotSuccess(Exception):
    """A result that is not a success was offered for storing."""


class StoreUnavailable(Exception):
    """The store could not be asked; the job runs rather than guess."""


class Store(Protocol):
    def get(self, key: str) -> dict[str, str] | None: ...

    def put(self, key: str, record: dict[str, str]) -> None: ...


class DirStore:
    """One JSON file per key in a folder. actions/cache/save stores the folder under the same key."""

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


def _gh(args: list[str]) -> str:
    try:
        done = subprocess.run(["gh", *args], capture_output=True, text=True, check=False, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise StoreUnavailable(str(error)) from error
    if done.returncode != 0:
        raise StoreUnavailable(done.stderr.strip() or f"gh exited {done.returncode}")
    return done.stdout


class ActionsCacheStore:
    """The read side of the Actions cache: a result exists when an entry with the key was made on develop, or, with
    `queue_entries`, in the merge queue. Only a green result is ever saved, so the entry existing is the whole record.
    It asks the cache list, which shows every ref's entries; a restore would see only its own ref's and the default
    branch's, and a queue ref's entries are neither develop's nor main's. It cannot write: actions/cache/save does."""

    def __init__(self, repo: str, run: Callable[[list[str]], str] = _gh, queue_entries: bool = False) -> None:
        self.repo = repo
        self.run = run
        self.queue_entries = queue_entries

    def _trusted(self, ref: object) -> bool:
        return ref == DEVELOP or (self.queue_entries and isinstance(ref, str) and ref.startswith(QUEUE_REF))

    def get(self, key: str) -> dict[str, str] | None:
        # The list filters by one exact ref, and a queue ref carries the pull request number and a sha.
        asked = ["-f", f"key={key}", "-f", "per_page=100"]
        if not self.queue_entries:
            asked += ["-f", f"ref={DEVELOP}"]
        out = self.run(["api", "-X", "GET", f"repos/{self.repo}/actions/caches", *asked])
        try:
            entries = json.loads(out)["actions_caches"]
        except (ValueError, KeyError, TypeError) as error:
            raise StoreUnavailable(f"the cache list was not the expected JSON: {error}") from error
        found = any(isinstance(e, dict) and e.get("key") == key and self._trusted(e.get("ref")) for e in entries)
        return {"conclusion": "success"} if found else None

    def put(self, key: str, record: dict[str, str]) -> None:
        raise NotCI(
            "a run that reads results cannot write one: actions/cache/save stores them, in a develop or queue job"
        )


@dataclass(frozen=True)
class Decision:
    key: str
    reuse: bool


@dataclass(frozen=True)
class JobResult:
    label: str
    key: str  # empty when the job cannot be cached: nothing is read or recorded for it
    reuse: bool
    reason: str = ""


def _files(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    out: list[Path] = []
    for folder, dirs, names in os.walk(path):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        out += [Path(folder) / n for n in sorted(names) if not n.endswith(".pyc")]
    return out


def _sources(member: str | list[str], root: Path) -> list[str]:
    listed = [member] if isinstance(member, str) else member
    return sorted({e for m in listed for e in input_set(m, root)})


def input_hash(
    member: str | list[str], env_names: list[str], root: Path = ROOT, env: Mapping[str, str] = os.environ
) -> str:
    """The hash of everything the job of workspace member directory `member` (or of several, a shared job) reads, the
    files that say how it runs, and the declared settings."""
    digest = hashlib.sha256()
    for entry in sorted(set(_sources(member, root)) | set(RECIPE)):
        for file in _files(root / entry):
            digest.update(f"file {file.relative_to(root)}\0".encode())
            digest.update(hashlib.sha256(file.read_bytes()).digest())
    for name in sorted(env_names):
        digest.update(f"env {name}={env.get(name, '<unset>')}\0".encode())
    return digest.hexdigest()


def undeclared_env_reads(member: str | list[str], declared: list[str], root: Path = ROOT) -> list[str]:
    """One entry per setting the member's input set reads by a literal name that the job did not declare: its name, the
    first file that reads it and how many more do. Scripts and experiments count too, since a test may run them."""
    allowed = set(declared) | NOT_SETTINGS
    readers: dict[str, list[str]] = {}
    for entry in _sources(member, root):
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


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-")


def decide(
    member: str, declared: list[str], store: Store, root: Path = ROOT, env: Mapping[str, str] = os.environ
) -> Decision:
    """Whether the job of `member` can reuse a stored green result. Raises UndeclaredSetting rather than replaying."""
    bad = undeclared_env_reads(member, declared, root)
    if bad:
        raise UndeclaredSetting("reads a setting the job does not declare: " + "; ".join(bad))
    key = f"ci-result-{_slug(member)}-{input_hash(member, declared, root, env)}"
    stored = store.get(key)
    return Decision(key, bool(stored) and stored.get("conclusion") == "success")


def may_store(env: Mapping[str, str]) -> bool:
    if env.get("GITHUB_ACTIONS") != "true":
        return False
    event = env.get("GITHUB_EVENT_NAME")
    return event == "merge_group" or (event == "push" and env.get("GITHUB_REF") == DEVELOP)


def may_read(env: Mapping[str, str]) -> bool:
    """A pull request, the merge queue and a push to develop read; a push to a release branch never does, and nothing
    reads under CI_FULL=true (a pull request titled [ci full] or labelled ci:full), which is how a person forces every
    suite for a change outside every input set."""
    if env.get("CI_FULL") == "true":
        return False
    event = env.get("GITHUB_EVENT_NAME")
    return event in ("pull_request", "merge_group") or (event == "push" and env.get("GITHUB_REF") == DEVELOP)


def reads_queue_entries(env: Mapping[str, str]) -> bool:
    """Develop and the queue trust what the queue passed on the same inputs; a pull request reads develop's entries
    only."""
    return env.get("GITHUB_EVENT_NAME") != "pull_request"


def record(store: Store, key: str, conclusion: str, env: Mapping[str, str] = os.environ) -> None:
    """Stores a green job's result under its key. Refuses outside CI on develop or in the merge queue, and refuses
    anything but a success: a stored failure would never replay, and its key could not be written again."""
    if not may_store(env):
        raise NotCI("results are stored only by CI, on a push to develop or in the merge queue")
    if conclusion != "success":
        raise NotSuccess(f"only a success is stored, not {conclusion!r}")
    store.put(key, {"conclusion": conclusion})


def load_settings(path: Path = SETTINGS_FILE) -> dict[str, list[str]]:
    """The settings each member declares, by member directory (config/ci-cache-settings.json)."""
    return json.loads(path.read_text(encoding="utf-8"))


def plan_jobs(
    entries: list[dict[str, str]],
    settings: Mapping[str, list[str]],
    store: Store | None,
    root: Path = ROOT,
    env: Mapping[str, str] = os.environ,
) -> list[JobResult]:
    """For each planned service job ({"service": names split by spaces, "part": ...}): its key, and whether a green
    result for it exists on develop. A job that reads an undeclared setting gets no key and runs."""
    reading = store is not None and may_read(env)
    # By members and declared settings: the checks and each test shard of one service share one hash. (hash, "") or
    # ("", why the job cannot be cached). A fault in the cache never fails the plan: the job runs, and says why.
    memo: dict[tuple[tuple[str, ...], tuple[str, ...]], tuple[str, str]] = {}
    out: list[JobResult] = []
    for entry in entries:
        label = f"{entry['service']} {entry['part']}"
        dirs = tuple(f"services/{name}" for name in entry["service"].split())
        declared = tuple(sorted({n for d in dirs for n in settings.get(d, [])}))
        if (dirs, declared) not in memo:
            try:
                bad = undeclared_env_reads(list(dirs), list(declared), root)
                memo[(dirs, declared)] = (
                    ("", "reads a setting the job does not declare: " + "; ".join(bad))
                    if bad
                    else (input_hash(list(dirs), list(declared), root, env), "")
                )
            except KeyError as error:
                memo[(dirs, declared)] = ("", f"{error.args[0]} is no workspace member")
            except (OSError, ValueError) as error:
                memo[(dirs, declared)] = ("", f"its input set could not be read: {error}")
        found, why = memo[(dirs, declared)]
        if not found:
            out.append(JobResult(label, "", False, why))
            continue
        key = f"ci-result-{_slug(label)}-{found}"
        reuse, reason = False, ""
        if reading:
            assert store is not None
            try:
                stored = store.get(key)
                reuse = bool(stored) and stored.get("conclusion") == "success"
            except StoreUnavailable as error:
                reason = f"the cache could not be asked: {error}"
        out.append(JobResult(label, key, reuse, reason))
    return out


def _store_from_env(env: Mapping[str, str]) -> Store | None:
    if env.get("CI_CACHE_DIR"):
        return DirStore(env["CI_CACHE_DIR"])
    if env.get("CI_CACHE_LOOKUP") == "gh" and env.get("GITHUB_REPOSITORY"):
        return ActionsCacheStore(env["GITHUB_REPOSITORY"], queue_entries=reads_queue_entries(env))
    return None


def cmd_jobs(raw: str) -> int:
    entries: list[dict[str, str]] = json.loads(raw)
    results = plan_jobs(entries, load_settings(), _store_from_env(os.environ))
    kept = [e for e, r in zip(entries, results, strict=True) if not r.reuse]
    for result in results:
        if result.reuse:
            print(
                f"::notice title=result cache::{result.label} reused: green on develop at {result.key}", file=sys.stderr
            )
        elif result.reason:
            print(
                f"::warning title=result cache::{result.label} runs and is not stored: {result.reason}", file=sys.stderr
            )
    compact = (",", ":")
    print(f"service_jobs={json.dumps(kept, separators=compact)}")
    print(f"cache_keys={json.dumps({r.label: r.key for r in results if r.key}, separators=compact)}")
    print(f"reused={json.dumps([r.label for r in results if r.reuse], separators=compact)}")
    return 0


def cmd_check() -> int:
    """Every service declares each setting its input set reads: the failure `plan_jobs` would only warn about."""
    settings = load_settings()
    failed = 0
    for directory in sorted(d for d, _ in members().values() if d.startswith("services/")):
        bad = undeclared_env_reads(directory, settings.get(directory, []))
        if bad:
            failed += 1
            print(f"{directory} reads settings it does not declare in config/ci-cache-settings.json:")
            print("".join(f"  {line}\n" for line in bad), end="")
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    jobs = sub.add_parser("jobs")
    jobs.add_argument("service_jobs", help="the plan's service_jobs, a JSON list")
    sub.add_parser("check")
    dec = sub.add_parser("decide")
    dec.add_argument("target", help="the member directory")
    dec.add_argument("--store", required=True)
    dec.add_argument("--env", nargs="*", default=[], help="the settings the job declares")
    rec = sub.add_parser("record")
    rec.add_argument("target", help="the key")
    rec.add_argument("conclusion")
    rec.add_argument("--store", required=True)
    a = ap.parse_args(argv)
    if a.command == "jobs":
        return cmd_jobs(a.service_jobs)
    if a.command == "check":
        return cmd_check()
    store = DirStore(a.store)
    if a.command == "record":
        try:
            record(store, a.target, a.conclusion)
        except (NotCI, NotSuccess) as error:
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
