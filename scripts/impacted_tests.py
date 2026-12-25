#!/usr/bin/env python3
"""Picks the test files a change can affect and runs only those, printing what it picked and why.

  make test-impacted BASE=origin/develop          # run the picks
  make test-impacted BASE=origin/develop PLAN=1   # print the picks only

The pick, by changed file:
- a test file: itself;
- a Python module under packages/*/src or services/*/src: every test file that imports that module (an import map read
  from the test files' own import lines, direct imports only), plus tests/test_<module>*.py in the same member; when
  neither exists, the member's own tests. Tests that reach the module through the app cannot be told apart, so a
  member of at most WHOLE_MEMBER_MAX test files is picked whole; above that an `unsure` note counts the member's test
  files that were not picked;
- any other file inside a Python member (migrations, seed, openapi.json): that member's whole tests folder;
- a script in scripts/: scripts/tests/test_<script>.py and the tests that import it;
- a gate file (config/*.json, changelog/**/*.json, .gitignore, .githooks/*, or any file in scripts/ that is not Python,
  such as a shell or Node gate): every test in scripts/tests, the only pytest that drives them, plus an `unsure` note;
- a deploy file: the scripts/tests files whose text names its path; when none does, every scripts/tests file plus an
  `unsure` note. Tests inside deploy/ are not picked yet. A pyproject.toml under deploy/ is shared like any other;
- a console file: the .test.ts beside it, or the console's own tests when none sits beside it; packages/usecase-runner:
  that package's own tests; apps/docs: its `build` script (`pnpm -C apps/docs build`), no Python test.
A change to the root uv.lock, pyproject.toml, Makefile or make/ can affect everything, so it is reported and left to the
full check (`make test`); the other picks still run.
- a file under docs/ or a Markdown file: the test files whose text names it (its path, or its last two path parts);
  prose and folder guides that no test names pick nothing; a docs file that is not prose and that no test names
  prints an `unsure` note, and a member's own Markdown (a seed) picks that member's tests with one.
A run with an `unsure` note ends with a line saying it is not proof and how many test files were not run.
A path the pick cannot place (outside every package and service, a script with no test and no importer, a module
nothing refers to) selects every Python test and prints an `unsure` note: never nothing.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD_FILES = ("uv.lock", "pyproject.toml", "Makefile", "package.json", "pnpm-lock.yaml")


SHARED_PREFIXES = ("packages/contracts/", "sdk/python/", ".github/")
# Files only scripts/tests drives: ci.yml runs `make checks` for any code change and `pytest scripts/tests` when
# scripts/ changes, so a service's own tests never reach a hook, a quarantine or leak list, a changelog fragment or a
# shell gate.
GATE_FILE = re.compile(r"^(config/[^/]+\.json|changelog/.+\.json|\.gitignore|\.githooks/.+|scripts/.+)$")


def needs_full(path: str) -> bool:
    """A file every service can feel: contracts, the Python SDK, any pyproject.toml, any workflow."""
    return path.startswith(SHARED_PREFIXES) or Path(path).name == "pyproject.toml"


def dependants(member: str, root: Path = ROOT) -> set[str]:
    """Members whose src imports `member`'s top-level package, directly or through another member."""
    tops: dict[str, str] = {}
    imports: dict[str, set[str]] = {}
    for top in ("packages", "services"):
        for src in sorted((root / top).glob("*/src")):
            m = f"{top}/{src.parent.name}"
            for pkg in src.iterdir():
                if pkg.is_dir() and not pkg.name.startswith(("_", ".")):
                    tops[pkg.name] = m
            text = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in src.rglob("*.py"))
            imports[m] = set(re.findall(r"^\s*(?:from|import)\s+([A-Za-z_]\w*)", text, re.MULTILINE))
    uses = {m: {tops[i] for i in names if i in tops and tops[i] != m} for m, names in imports.items()}
    found: set[str] = set()
    todo = [member]
    while todo:
        cur = todo.pop()
        for m, deps in uses.items():
            if cur in deps and m not in found and m != member:
                found.add(m)
                todo.append(m)
    return found


# A member with at most this many test files is run whole when one of its modules changes: the tests that reach the
# module through the app cannot be told apart, and that many files cost minutes. Above it only the tests that import
# or are named for the module run, and the pick says how many were left out.
WHOLE_MEMBER_MAX = 100


class UnknownBaseError(Exception):
    """The base ref is not in the repository, so no side of the history can be called the base's."""


def changed_files(base: str, root: Path = ROOT) -> list[str]:
    """Files the branch changed since its merge base with `base`, working tree included, plus untracked files, so what
    a merge of `base` into the branch brought in is never counted. A moved file counts where it was and where it
    went, since the tests of both places can break. On a merge commit `base` already holds (the base branch's own
    merge) with nothing uncommitted, that is what the merge brought in against its first parent; with an edit on top
    (a branch just cut from the base) only the edit counts. A base the repository does not have, or one with no
    history in common, is an error, never a guess: the first parent is the base only in a pull request's merge
    checkout, which passes `HEAD^1`."""

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)

    if git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").returncode:
        raise UnknownBaseError(base)
    fork = git("merge-base", base, "HEAD")
    if fork.returncode:
        raise UnknownBaseError(base)
    side = fork.stdout.strip()
    untracked = _git("ls-files", "--others", "--exclude-standard", root=root)
    head, *parents = _git("rev-list", "--parents", "-n", "1", "HEAD", root=root)[0].split()
    if side == head and len(parents) > 1 and not untracked and not _git("diff", "--name-only", "HEAD", root=root):
        side = parents[0]
    return sorted({*_git("diff", "--name-only", "--no-renames", side, root=root), *untracked})


def _git(*args: str, root: Path = ROOT) -> list[str]:
    out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout
    return [line for line in out.splitlines() if line]


def member_of(path: str) -> str | None:
    """`packages/<x>` or `services/<x>` for a file inside one, else None."""
    parts = path.split("/")
    return "/".join(parts[:2]) if len(parts) > 2 and parts[0] in ("packages", "services") else None


def module_of(path: str) -> str | None:
    """Dotted module name for src/<pkg>/.../x.py ("ops_store.audit"); the package itself for __init__.py."""
    m = re.match(r"(?:packages|services)/[^/]+/src/(.+)\.py$", path)
    if not m:
        return None
    dotted = m[1].replace("/", ".")
    return dotted.removesuffix(".__init__")


def python_tests(root: Path = ROOT) -> list[str]:
    found: list[str] = []
    for top in ("packages", "services", "scripts/tests"):
        base = root / top
        if base.is_dir():
            found += [
                str(p.relative_to(root))
                for p in base.rglob("test_*.py")
                if not {".venv", "node_modules"} & set(p.parts)
            ]
    return sorted(found)


def importers(module: str, tests: dict[str, str]) -> list[str]:
    """Test files with an import line for `module`, or `from <parent> import <leaf>`."""
    full = re.compile(rf"^\s*(?:from|import)\s+{re.escape(module)}(?:\s|$|\.|,)", re.MULTILINE)
    parent, _, leaf = module.rpartition(".")
    via_parent = (
        re.compile(rf"^\s*from\s+{re.escape(parent)}\s+import\s+[^\n]*\b{re.escape(leaf)}\b", re.MULTILINE)
        if parent
        else None
    )
    return [t for t, text in tests.items() if full.search(text) or (via_parent and via_parent.search(text))]


class LeftOut(str):
    """An `unsure:` note that also counts the test files it says were not picked."""

    left: int

    def __new__(cls, text: str, left: int) -> LeftOut:
        note = super().__new__(cls, text)
        note.left = left
        return note


GUIDES = ("README.md", "CLAUDE.md", "AGENTS.md")


# The picker's own tests hold paths as data, so they are never a file's readers.
OWN_TESTS = re.compile(r"^scripts/tests/test_(impacted|ci_local)")


def reads(f: str, text: dict[str, str], *, gone: bool = False) -> list[str]:
    """Test files whose text names `f`: by its path, or by its last two parts on whole path parts
    (`lib/deployed_guard.py`, never `mylib/deployed_guard.py`), the way a test that reads a file beside it writes the
    name. A bare file name is not a match: every guide is README.md. A file that is `gone` is matched by its whole
    path only."""
    tail = "/".join(f.split("/")[-2:])
    by_tail = None if gone or "/" not in tail else re.compile(rf"(?<![\w-]){re.escape(tail)}")
    return [
        t
        for t, body in text.items()
        if not OWN_TESTS.match(t) and (f in body or (by_tail is not None and by_tail.search(body)))
    ]


def pick(changed: list[str], root: Path = ROOT) -> tuple[dict[str, list[str]], list[tuple[str, str]], list[str]]:
    """(python tests by reason, console/package node tests as (cwd, file), notes)."""
    all_tests = python_tests(root)
    text = {t: (root / t).read_text(encoding="utf-8", errors="replace") for t in all_tests}
    py: dict[str, list[str]] = {}
    node: list[tuple[str, str]] = []
    notes: list[str] = []

    def add(test: str, why: str) -> None:
        py.setdefault(test, []).append(why)

    script_tests = [t for t in all_tests if t.startswith("scripts/tests/")]
    # Changed modules of a member too large to run whole, by member: counted once, after everything is picked.
    narrow: dict[str, list[tuple[str, str]]] = {}

    def unplaced(f: str) -> None:
        notes.append(f"unsure: {f} has no test and no dependant that selection can find; every Python test is picked")
        for t in all_tests:
            add(t, f"{f} cannot be placed")

    for f in changed:
        if f in BUILD_FILES or f.startswith("make/"):
            notes.append(f"{f}: shared build file, can affect everything; run `make test` for the full check")
            continue
        if f.endswith(".md") or f.startswith("docs/"):
            # Prose is tested by nothing, but tests do read some of these: use-case helpers, the roles page, seeds.
            if Path(f).name in GUIDES:
                continue
            gone = not (root / f).is_file()
            named = reads(f, text, gone=gone)
            for t in named:
                add(t, f"names {f}")
            home = member_of(f)
            if named or gone or (f.endswith(".md") and home is None):
                continue
            if home is None:
                notes.append(f"unsure: {f} is not prose and no test names it, so nothing is picked for it")
                continue
            notes.append(f"unsure: {f} is not prose and no test names it; {home}'s own tests are picked")
            for t in all_tests:
                if t.startswith(home + "/"):
                    add(t, f"{f} is in {home}, whole package tests")
            continue
        if needs_full(f):
            for t in all_tests:
                add(t, f"{f} is shared: every Python test")
            continue
        if f in text:
            add(f, "changed itself")
            continue
        if f.startswith("scripts/") and f.endswith(".py"):
            stem = Path(f).stem
            same = f"scripts/tests/test_{stem.replace('-', '_')}.py"
            if same in text:
                add(same, f"tests {f}")
            hits = importers(stem.replace("-", "_"), text)
            for t in hits:
                add(t, f"imports {stem}")
            if same not in text and not hits:
                unplaced(f)
            continue
        if GATE_FILE.match(f) or f.startswith("deploy/"):
            # A deploy file picks the script tests that name it; a gate file, or a deploy file no script test names,
            # picks them all.
            named = [t for t in script_tests if f in text[t]] if f.startswith("deploy/") else []
            for t in named:
                add(t, f"names {f}")
            if not named and script_tests:
                notes.append(
                    f"unsure: {f} is a gate, config or deploy file only the script tests drive; scripts/tests is picked"
                )
                for t in script_tests:
                    add(t, f"{f} is driven by the script tests only")
            elif not named:
                unplaced(f)
            continue
        if f.startswith("apps/docs/"):
            # No test files: its build (links, tables, icons, then next build) is the only check.
            if ("apps/docs", "build") not in node:
                node.append(("apps/docs", "build"))
            continue
        if f.startswith("apps/console/src/") and f.endswith((".ts", ".tsx")):
            beside = re.sub(r"\.tsx?$", ".test.ts", f)
            if f.endswith(".test.ts") and not (root / f).is_file():
                notes.append(f"{f} no longer exists (moved or deleted), so it is not run")
            elif f.endswith(".test.ts"):
                node.append(("apps/console", f.removeprefix("apps/console/")))
            elif (root / beside).is_file():
                node.append(("apps/console", beside.removeprefix("apps/console/")))
            elif ("apps/console", "src/**/*.test.ts") not in node:
                # A console file nothing tests directly still feeds pages and hooks that something does.
                node.append(("apps/console", "src/**/*.test.ts"))
            continue
        if f.startswith("packages/usecase-runner/"):
            if (root / "packages/usecase-runner").is_dir() and ("packages/usecase-runner", "src/*.test.ts") not in node:
                node.append(("packages/usecase-runner", "src/*.test.ts"))
            continue
        member = member_of(f)
        if member is None:
            unplaced(f)
            continue
        before = sum(len(v) for v in py.values())
        for dep in sorted(dependants(member, root)):
            for t in all_tests:
                if t.startswith(dep + "/"):
                    add(t, f"{dep} imports {member}")
        mod = module_of(f)
        if mod is not None:
            leaf = f"test_{mod.rsplit('.', 1)[-1]}"
            hits = importers(mod, text)
            named = [t for t in all_tests if t.startswith(member + "/") and Path(t).name.startswith(leaf)]
            for t in hits:
                add(t, f"imports {mod}")
            for t in named:
                add(t, f"named for {mod}")
            own = [t for t in all_tests if t.startswith(member + "/")]
            if not hits and not named:
                # Callers reach the module through the package's own names (`from pkg import X`), which an import
                # line map cannot see; the member's own tests are the nearest safe pick.
                for t in own:
                    add(t, f"no test imports {mod}; {member}'s own tests")
            elif len(own) <= WHOLE_MEMBER_MAX:
                # A test that imports the module says nothing about the ones that reach it through the app.
                for t in own:
                    if t not in hits and t not in named:
                        add(t, f"{member} has {len(own)} test files: its whole suite for {mod}")
            else:
                narrow.setdefault(member, []).append((f, mod))
        elif member and (root / member / "tests").is_dir():
            for t in all_tests:
                if t.startswith(member + "/tests/"):
                    add(t, f"{f} is in {member}, whole package tests")
        if sum(len(v) for v in py.values()) == before:
            # Selection that cannot place a change runs everything: never nothing.
            unplaced(f)
    for member, files in narrow.items():
        left = [t for t in all_tests if t.startswith(member + "/") and t not in py]
        if left:
            notes.append(
                LeftOut(
                    f"unsure: {', '.join(f for f, _ in files)}: only the tests that import or are named for "
                    f"{', '.join(mod for _, mod in files)} are picked; the other {len(left)} test files of {member} "
                    f"may reach the change through the app and are not run (make test PKG={member} runs them all)",
                    len(left),
                )
            )
    return py, node, notes


def is_script(key: str) -> bool:
    """A node pick that names a package script (`build`) rather than a test file or glob."""
    return re.fullmatch(r"[\w:-]+", key) is not None


def commands(py: dict[str, list[str]], node: list[tuple[str, str]]) -> list[tuple[list[str], Path]]:
    """One command per member for Python (make test PKG= T=, which honours T), one per node folder."""
    by_member: dict[str, list[str]] = {}
    for t in sorted(py):
        by_member.setdefault(member_of(t) or ".", []).append(t)
    out: list[tuple[list[str], Path]] = []
    for member, files in by_member.items():
        if member == ".":
            out.append((["uv", "run", "pytest", "-q", *files], ROOT))
        else:
            rel = " ".join(f.removeprefix(member + "/") for f in files)
            # Several files of a service: make gives it that many workers, up to its cap, when the suite is on
            # its list of suites proven safe in parallel (PAR_AUTO, make/env.mk), and one worker otherwise.
            workers = [f"PAR_AUTO={len(files)}"] if member.startswith("services/") and len(files) > 1 else []
            out.append((["make", "-s", "test", f"PKG={member}", f"T={rel}", *workers], ROOT))
    grouped: dict[str, list[str]] = {}
    for cwd, f in node:
        if is_script(f):
            out.append((["pnpm", "-C", cwd, f], ROOT))
        else:
            grouped.setdefault(cwd, []).append(f)
    for cwd, files in grouped.items():
        out.append((["node", "--test", *sorted(set(files))], ROOT / cwd))
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="origin/develop")
    ap.add_argument("--list", action="store_true", help="print the picks and stop")
    ap.add_argument("--files", nargs="*", help="use these changed files instead of git (for checks)")
    args = ap.parse_args(argv)
    try:
        changed = args.files if args.files is not None else changed_files(args.base)
    except UnknownBaseError:
        print(
            f"impacted_tests: base {args.base!r} is not in this repository or shares no history with HEAD, so nothing "
            "is picked. Fetch it or name another (make test-impacted BASE=<ref>; BASE=HEAD^1 in a pull request's "
            "merge checkout).",
            file=sys.stderr,
        )
        return 2
    py, node, notes = pick(changed)
    print(f"test-impacted: {len(changed)} changed file(s) since {args.base}")
    # Tests picked for one identical reason print as one line, so a whole-package pick stays readable.
    by_reason: dict[str, list[str]] = {}
    for t, why in sorted(py.items()):
        by_reason.setdefault("; ".join(dict.fromkeys(why)), []).append(t)
    for why, tests in by_reason.items():
        shown = tests[0] if len(tests) == 1 else f"{len(tests)} files in {member_of(tests[0]) or 'scripts/tests'}"
        print(f"  pick {shown}  ({why})")
    for cwd, f in node:
        print(f"  pick {cwd}/{f}  ({'package script' if is_script(f) else 'console/package test'})")
    for n in notes:
        print(f"  note {n}")
    cmds = commands(py, node)
    unsure = [n for n in notes if n.startswith("unsure:")]
    left = sum(n.left for n in notes if isinstance(n, LeftOut))
    # The last line of every run: a green pick with an unsure note has not run everything the change can break.
    caveat = (
        f"test-impacted: not proof: {len(unsure)} unsure note(s) above"
        + (f", {left} test file(s) that may be affected were not run" if left else "")
        if unsure
        else ""
    )
    if not cmds or args.list:
        if not cmds:
            print("test-impacted: nothing to run")
        if caveat:
            print(caveat)
        return 0
    failed = 0
    for cmd, cwd in cmds:
        print(f"$ {' '.join(cmd)}", flush=True)
        failed |= subprocess.run(cmd, cwd=cwd, check=False).returncode != 0
    print("test-impacted: " + ("FAILED" if failed else "green"))
    if caveat:
        print(caveat)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
