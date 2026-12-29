"""Warns when a change adds more tests than its budget (docs/architecture/standards/testing.md, TS2). One line, and
exit 0 whatever the change holds: more tests need a written reason, which a person reads. Only an option it does not
know is an error.

  python3 scripts/check_test_budget.py [--base REF] [--root DIR]

The budget is 5 new tests for a small change, 10 for a medium one and 15 for a large one (check_test_ownership.py).
Small is under 100 changed lines and large over 400, the pre-push hook's sizes (push_gate.py), without lockfiles,
generated files and fixtures. The lines of test files are left out as well, so tests do not raise their own budget.

A new test is one the change's start does not have:

  - Python: a `test*` function, or a method of a `Test*` or `TestCase` class, in a `test_*.py` or `*_test.py` file;
  - JavaScript and TypeScript: a `test(...)` or `it(...)` that starts a line of a `*.test.*`, `*.spec.*` or
    `*.browser.*` file.

One function with several inputs (`parametrize`, `test.each`, a loop around `test(`) is one test. A test that a removed
one matches, by its name or by its body, was moved or renamed and is not new. Not counted: a use case script's checks, a
script's `--self-test` cases, a subtest (`t.test(`).

The change is what is staged or committed since --base; without it the start is what scripts/ci-own-base.sh prints for
$BASE_SHA (origin/develop when unset), so what a merge of develop brought is not counted. Nothing is counted, and the
line says why, without a base to compare with (a shallow copy), and for a merge queue run, a push or a release, which
hold several changes. The test is scripts/tests/test_check_test_budget.py.

check_test_ownership.py has a counter of its own, for one commit: it reads the added lines beside that commit's message,
so a moved test is new to it. This one reads a whole change.
"""

from __future__ import annotations

import argparse
import ast
import copy
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_migration_parents import resolve_base
from check_test_ownership import BUDGET
from push_gate import LARGE_LINES, SMALL_LINES, UNCOUNTED

ROOT = Path(__file__).resolve().parents[1]
PYTHON_TESTS = re.compile(r"(^|/)(test_[^/]*|[^/]*_test)\.py$")
SCRIPT_TESTS = re.compile(r"\.(test|spec|browser)\.[mc]?[jt]sx?$")
# A test at the start of a line; `test.describe(` and `test.beforeEach(` hold or prepare tests and are none.
SCRIPT_TEST = re.compile(r"^[ \t]*(?:await[ \t]+)?(?:test|it)(?:\.(?:only|skip|todo|concurrent|each))*[ \t]*[(`]", re.M)
BLOCK_COMMENT = re.compile(r"^[ \t]*/\*.*?\*/", re.M | re.S)
TITLE = re.compile(r"""\s*(?:(['"`])((?:\\.|(?!\1)[^\\])*)\1|([^,\n]*))""", re.S)

# (name, body without the name)
Test = tuple[str, str]


class Unreadable(Exception):
    """git could not read what was asked, so the count is unknown, not zero."""


def git(root: Path, *args: str, stdin: bytes | None = None) -> bytes:
    done = subprocess.run(["git", "-C", str(root), *args], input=stdin, capture_output=True, check=False)
    if done.returncode:
        raise Unreadable((done.stderr.decode(errors="replace").strip().splitlines() or ["git failed"])[-1])
    return done.stdout


def _holds_tests(node: ast.ClassDef) -> bool:
    return node.name.startswith("Test") or any(ast.unparse(base).endswith("TestCase") for base in node.bases)


def _functions(body: Iterable[ast.stmt]) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef]:
    for node in body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if node.name.startswith("test"):
                yield node
        elif isinstance(node, ast.If | ast.Try) or (isinstance(node, ast.ClassDef) and _holds_tests(node)):
            yield from _functions(node.body)


def python_tests(text: str) -> list[Test]:
    out: list[Test] = []
    for node in _functions(ast.parse(text).body):
        nameless = copy.copy(node)
        nameless.name = ""
        out.append((node.name, ast.dump(nameless)))
    return out


def script_tests(text: str) -> list[Test]:
    # Looked for up to the last `*/` only: past it, each `/*` would read the rest of the file and find no end.
    before, end, rest = text.rpartition("*/")
    text = BLOCK_COMMENT.sub("", before + end) + rest
    starts = list(SCRIPT_TEST.finditer(text))
    out: list[Test] = []
    for i, found in enumerate(starts):
        after = starts[i + 1].start() if i + 1 < len(starts) else len(text)
        title = TITLE.match(text, found.end())
        end = title.end() if title else found.end()
        name = (title.group(2) or title.group(3) or "") if title else ""
        out.append((name.strip(), text[end:after].strip()))
    return out


def tests_of(path: str, text: str) -> list[Test]:
    if UNCOUNTED.search(path):
        return []
    if SCRIPT_TESTS.search(path):
        return script_tests(text)
    try:
        return python_tests(text) if PYTHON_TESTS.search(path) else []
    except (SyntaxError, ValueError, RecursionError):  # a file this cannot walk counts as none, the rest still count
        return []


def changed_files(root: Path, base: str) -> list[tuple[str, str, str]]:
    """(path, its blob at the base, its blob now) of each file the change touches; all zeros where there is none."""
    raw = git(root, "diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev", base).decode(errors="replace")
    parts = raw.split("\0")
    return [(path, head.split()[2], head.split()[3]) for head, path in zip(parts[::2], parts[1::2], strict=False)]


def blobs(root: Path, shas: list[str]) -> dict[str, str]:
    """The text of each blob, read with one `git cat-file --batch`."""
    wanted = [s for s in dict.fromkeys(shas) if s.strip("0")]
    shown, at = git(root, "cat-file", "--batch", stdin="".join(f"{s}\n" for s in wanted).encode()), 0
    out: dict[str, str] = {}
    for sha in wanted:
        end = shown.index(b"\n", at)
        header = shown[at:end].split()
        if len(header) != 3:
            raise Unreadable(f"{sha[:9]} is not in this copy")
        out[sha] = shown[end + 1 : end + 1 + int(header[2])].decode(errors="replace")
        at = end + 1 + int(header[2]) + 1
    return out


def new_tests(root: Path, base: str) -> list[str]:
    """The names of the tests the change adds: each one that is there now and not at the base, less those a removed test
    matches by name (it moved) or by body (it was renamed)."""
    files = [f for f in changed_files(root, base) if PYTHON_TESTS.search(f[0]) or SCRIPT_TESTS.search(f[0])]
    text = blobs(root, [sha for _, *pair in files for sha in pair])
    added: Counter[Test] = Counter()
    removed: Counter[Test] = Counter()
    for path, before, after in files:
        was, now = (Counter(tests_of(path, text.get(sha, ""))) for sha in (before, after))
        added += now - was
        removed += was - now
    for part in (0, 1):
        left = Counter(test[part] for test in removed.elements())
        for test in list(added.elements()):
            if left[test[part]]:
                left[test[part]] -= 1
                added[test] -= 1
                gone = next(t for t in removed.elements() if t[part] == test[part])
                removed[gone] -= 1
    return sorted(name for name, _ in added.elements())


def size(root: Path, base: str) -> str:
    """Small, medium or large by changed lines, without what the pre-push hook leaves out and without test files."""
    total = 0
    for row in git(root, "diff", "--cached", "--numstat", "--no-renames", base).decode(errors="replace").splitlines():
        more, less, name = row.split("\t", 2)
        if more != "-" and not any(left.search(name) for left in (UNCOUNTED, PYTHON_TESTS, SCRIPT_TESTS)):
            total += int(more) + int(less)
    return "small" if total < SMALL_LINES else "large" if total > LARGE_LINES else "medium"


def several_changes() -> str | None:
    """What this run compares when it is more than one change, or None: GitHub names the event."""
    event = os.environ.get("GITHUB_EVENT_NAME", "") if os.environ.get("GITHUB_ACTIONS") else ""
    if event == "pull_request":
        return "a release" if os.environ.get("GITHUB_BASE_REF") == "main" else None
    return f"a {event} run" if event else None


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="warn when a change adds more tests than its budget")
    ap.add_argument("--base")
    ap.add_argument("--root", type=Path, default=ROOT)
    args = ap.parse_args(argv)
    if several := several_changes():
        print(f"check-test-budget: {several} is not one change, so no budget applies")
        return 0
    base = args.base
    try:
        base = resolve_base(args.root, base)
        if not base:
            print(
                "check-test-budget: not counted, no base to compare with (git fetch origin develop, with its history)"
            )
            return 0
        new, kind = new_tests(args.root, base), size(args.root, base)
    except Exception as err:  # whatever a file holds, this only warns and never stops a change
        why = " ".join(str(err).split())[:200]
        since = f" since {base[:9]}" if base else ""
        print(f"check-test-budget: not counted, the change{since} cannot be read: {type(err).__name__}: {why}")
        return 0
    budget = BUDGET[kind]
    if len(new) > budget:
        warning = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "warning: "
        print(
            f"{warning}check-test-budget: {len(new)} new tests, over the budget of {budget} for a {kind} change (TS2): "
            "delete those that repeat a check, or give the reason in the pull request"
        )
    else:
        print(f"check-test-budget: new tests: {len(new)}, budget: {budget} for a {kind} change")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
