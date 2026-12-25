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
- a script in scripts/: scripts/tests/test_<script>.py, the tests that import it, the tests of every script that
  imports it (straight or through another script), and the tests that name its path;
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
- a console file: also the console tests that import it; the console's other tests are then counted in an `unsure`
  note, since one can still reach it through another module.
The rule under all of it: when the pick cannot show that every test reaching a changed file is picked, it prints an
`unsure` note with the count of test files not picked (a shared build file, a large member, the console, and the
tests under deploy/ and sdk/python/tests, which this script never runs), and the run ends with a line saying it is
not proof and how many test files were not run.
A path the pick cannot place (outside every package and service, a script with no test and no importer, a module
nothing refers to) selects every Python test and prints an `unsure` note: never nothing.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Iterable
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
    """Members whose src or tests import `member`'s top-level package, directly or through another member: a
    service that uses a package only in its tests still breaks when the package changes."""
    tops: dict[str, str] = {}
    imports: dict[str, set[str]] = {}
    for top in ("packages", "services"):
        for src in sorted((root / top).glob("*/src")):
            m = f"{top}/{src.parent.name}"
            for pkg in src.iterdir():
                if pkg.is_dir() and not pkg.name.startswith(("_", ".")):
                    tops[pkg.name] = m
            code = [*src.rglob("*.py"), *(src.parent / "tests").rglob("*.py")]
            text = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in code)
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
    """An `unsure:` note that also holds the test files it says were not picked, so a run counts each one once."""

    files: frozenset[str]

    def __new__(cls, text: str, files: Iterable[str]) -> LeftOut:
        note = super().__new__(cls, text)
        note.files = frozenset(files)
        return note

    @property
    def left(self) -> int:
        return len(self.files)


GUIDES = ("README.md", "CLAUDE.md", "AGENTS.md")


# The picker's own tests hold paths as data, so they are never a file's readers.
OWN_TESTS = re.compile(r"^scripts/tests/test_(impacted|ci_local)")


def reads(f: str, text: dict[str, str], *, gone: bool = False) -> list[str]:
    """Test files whose text names `f`: by its path, or by its last two parts on whole path parts
    (`lib/deployed_guard.py`, never `mylib/deployed_guard.py`), the way a test that reads a file beside it writes the
    name. A bare file name is not a match: every guide is README.md, and the root README.md is not the one a longer
    path names. A file that is `gone` is matched by its whole path only."""
    tail = "/".join(f.split("/")[-2:])
    whole = re.compile(rf"(?<![\w/.-]){re.escape(f)}") if "/" in f else None
    by_tail = None if gone or "/" not in tail else re.compile(rf"(?<![\w-]){re.escape(tail)}")
    return [
        t
        for t, body in text.items()
        if not OWN_TESTS.match(t)
        and ((whole is not None and whole.search(body)) or (by_tail is not None and by_tail.search(body)))
    ]


def script_users(stem: str, root: Path = ROOT) -> dict[str, str]:
    """Scripts that import the script `stem`, straight or through another script: each with the script it imports on
    the way. A test of one of them reaches `stem` without naming it."""
    found: dict[str, str] = {}
    scripts = {
        p.stem: p.read_text(encoding="utf-8", errors="replace")
        for p in (root / "scripts").rglob("*.py")
        if "tests" not in p.parts and not {".venv", "node_modules"} & set(p.parts)
    }
    todo = [stem]
    while todo:
        cur = todo.pop()
        uses = re.compile(rf"^\s*(?:from|import)\s+{re.escape(cur)}(?:\s|$|\.|,)", re.MULTILINE)
        for name, body in scripts.items():
            if name != stem and name not in found and uses.search(body):
                found[name] = cur
                todo.append(name)
    return found


def console_importers(f: str, root: Path = ROOT) -> list[str]:
    """The console's test files that import the source file `f`, by a relative path or the `@/` alias for `src/`."""
    src = root / "apps/console/src"
    target = re.sub(r"\.tsx?$", "", f)
    found: list[str] = []
    for test in sorted(src.rglob("*.test.ts")):
        here = test.parent.relative_to(root)
        for spec in re.findall(
            r"""(?:from|import)\s*\(?\s*['"]([^'"]+)['"]""", test.read_text(encoding="utf-8", errors="replace")
        ):
            if spec.startswith("@/"):
                path = f"apps/console/src/{spec[2:]}"
            elif spec.startswith("."):
                path = os.path.normpath(str(here / spec))
            else:
                continue
            if re.sub(r"\.tsx?$", "", path) in (target, re.sub(r"/index$", "", target)):
                found.append(str(test.relative_to(root)))
                break
    return found


# Python tests the picker never runs, by the folder a change to which they answer for.
OUTSIDE_TESTS = ("deploy", "sdk/python/tests")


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
    # The other doubts, counted the same way: build files (every test), console files (the console's tests) and
    # changes whose tests the picker never runs (OUTSIDE_TESTS).
    build: list[str] = []
    console: list[str] = []
    outside: dict[str, list[str]] = {}

    def unplaced(f: str) -> None:
        notes.append(f"unsure: {f} has no test and no dependant that selection can find; every Python test is picked")
        for t in all_tests:
            add(t, f"{f} cannot be placed")

    for f in changed:
        for top in OUTSIDE_TESTS:
            if f.startswith(top.split("/tests")[0] + "/"):
                outside.setdefault(top, []).append(f)
        if f in BUILD_FILES or f.startswith("make/"):
            build.append(f)
            continue
        if f.endswith(".md") or f.startswith("docs/"):
            # Prose is tested by nothing, but tests do read some of these: use-case helpers, the roles page, seeds,
            # and now and then a folder's guide.
            gone = not (root / f).is_file()
            named = reads(f, text, gone=gone)
            for t in named:
                add(t, f"names {f}")
            home = member_of(f)
            if named or gone or Path(f).name in GUIDES or (f.endswith(".md") and home is None):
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
            # Its own test, the tests that import it, the tests of every script that imports it (a test of the
            # caller breaks with it), and the tests that run it by path.
            stem = Path(f).stem.replace("-", "_")
            before = len(py)
            via = {stem: "", **dict.fromkeys(script_users(stem, root), f", which reaches {stem}")}
            for name, how in via.items():
                same = f"scripts/tests/test_{name}.py"
                if same in text:
                    add(same, f"tests {f}" if name == stem else f"tests {name}{how}")
                for t in importers(name, text):
                    add(t, f"imports {name}{how}")
            for t in reads(f, text):
                add(t, f"names {f}")
            if len(py) == before and not any(
                f"tests {f}" in why or f"names {f}" in why for v in py.values() for why in v
            ):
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
            else:
                near = [beside] if (root / beside).is_file() else []
                near += [t for t in console_importers(f, root) if t not in near]
                for t in near:
                    if ("apps/console", t.removeprefix("apps/console/")) not in node:
                        node.append(("apps/console", t.removeprefix("apps/console/")))
                if near:
                    # Other tests can still reach the file through a page or a hook that imports it.
                    console.append(f)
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
                    left,
                )
            )
    if console and ("apps/console", "src/**/*.test.ts") not in node:
        picked = {f"apps/console/{t}" for cwd, t in node if cwd == "apps/console"}
        every = [str(p.relative_to(root)) for p in sorted((root / "apps/console/src").rglob("*.test.ts"))]
        left = [t for t in every if t not in picked]
        if left:
            notes.append(
                LeftOut(
                    f"unsure: {', '.join(console)}: only the tests beside or importing a changed console file are "
                    f"picked; the other {len(left)} console test files may reach it through another module and are "
                    "not run (pnpm -C apps/console test runs them all)",
                    left,
                )
            )
    for top, files in outside.items():
        never = sorted(
            str(p.relative_to(root))
            for p in (root / top).rglob("test_*.py")
            if not {".venv", "node_modules"} & set(p.parts)
        )
        if never:
            notes.append(
                LeftOut(
                    f"unsure: {', '.join(files)}: the {len(never)} test files under {top} are never run by this pick",
                    never,
                )
            )
    if build:
        left = [t for t in all_tests if t not in py]
        if left:
            notes.append(
                LeftOut(
                    f"unsure: {', '.join(build)}: shared build file, can affect everything; the {len(left)} Python "
                    "test files not picked are not run: `make test` for the full check",
                    left,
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
    left = len({t for n in notes if isinstance(n, LeftOut) for t in n.files})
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
