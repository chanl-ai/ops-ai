"""Fails on a second copy of a function or component, in Python, TypeScript and JavaScript (standard LY7: one owner
per job).

Every function of product code and scripts is read by its language's own parser (`ast` here, TypeScript's in
second_copies.mjs) and written as a shape: its tree, with its own name, arguments, locals and inner functions numbered
as they first appear, and types, comments, constants and literals left out. What it uses from outside stays: free names,
members, keys and arguments given by name, and the text of an address or a SQL statement. None, True and False (null,
true and false in TypeScript) stay as well. Two functions of FLOOR nodes
or more with one shape are the same code. So a component under a new name, with other names for its state and its
callbacks, is a copy, and a call to another address is none. What the check does not see is listed under LY7 in
docs/architecture/standards/layers.md.

What is there today is in scripts/second-copies-baseline.txt: a row `<path> <function>` for each place, and the places
that are the same code in one block. A place that is not listed in its code's block fails. A row whose place is no
copy any more, whose file moved, or whose function has a new name or a class around it in the same file, the old name
gone from it, stops nobody: a note asks for `--update`, which takes the row off or follows it, and never adds one. A new
name in a new file fails. A copy that has to stay gets its row by hand with the reason in a `#` line of its block.
`--commits` reads the list's history (scripts/baseline_history.py): a row added there, a function's new name too, fails
without that reason, and with it needs a maintainer's approving review on the pull request. A row that an earlier list
had without a reason, its file not moved since, needs the review and no reason, so a removal can be reverted; a file
that git shows as renamed needs neither.

It runs with the list of checks (`make checks`): in `make verify`, on a pull request and in the merge queue. The commit
hook runs that list only with OPS_FULL_HOOK set, and the push hook does not run this check.

  uv run python scripts/check_second_copies.py            # needs `pnpm install`, for TypeScript's parser
  uv run python scripts/check_second_copies.py --update   # drop the rows of gone copies, follow a move or a new name
  uv run python scripts/check_second_copies.py --seed     # the first list, for a checkout with none
  uv run python scripts/check_second_copies.py --commits  # rows added since the list began; `make checks-history`
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parent))
import baseline_history

ROOT = Path(__file__).resolve().parents[1]
LIST = "scripts/second-copies-baseline.txt"
LIST_BEGAN = "d51ea813f58c9a9bcc0dbe5b51f503cbf43bda1a"
READER = Path(__file__).with_name("second_copies.mjs")
TIMEOUT_S = 120
# Nodes of a function's tree; under it are the short wrappers many files hold alike.
FLOOR = 28
# A callback written in place is read with the function it stands in, and by itself only when it is long.
INLINE_FLOOR = 60
READ = ("services", "packages", "apps", "sdk", "builtin-plugins", "scripts", "deploy")
SCRIPTS = (".ts", ".tsx", ".js", ".jsx", ".mjs")
# Folders left out at any depth, beside the ones whose name starts with a dot: installed, built, generated or test code.
LEFT_OUT = {
    "node_modules", "dist", "generated", "_generated", "migrations", "fixtures", "tests", "__tests__", "experiments",
}  # fmt: skip
LEFT_OUT_PATHS = {"sdk/typescript/test"}
TEST_FILE = re.compile(r"^(test_.*|.*_test|conftest)\.py$|\.(test|spec)\.\w+$|\.d\.ts$")
GENERATED = re.compile(r"\bdo not edit\b.{0,20}$|@generated\b", re.IGNORECASE)
# A component library's own files: they are taken as they come and repeat each other.
LIBRARY = ("apps/console/src/components/ui/", "apps/console/src/components/ai-elements/")
HEADER = """\
# Functions and components that are the same code in more than one place: `<path> <function>`, one block for each code.
# This list only shrinks: `uv run python scripts/check_second_copies.py --update` drops the copies that are gone and
# follows a moved file or a new name. A new row needs its reason in a `#` line above it and a maintainer's review.
"""


class CannotCheckError(Exception):
    """The check could not read what it needs, so it says why and fails; it never passes unread."""


@dataclass(frozen=True, order=True)
class Place:
    path: str
    line: int
    name: str

    @property
    def row(self) -> str:
        return f"{self.path} {self.name}"

    def __str__(self) -> str:
        return f"{self.path}:{self.line} `{self.name}`"


@dataclass(frozen=True)
class Found:
    place: Place
    shape: str | None  # None for one too small to compare
    around: Place | None  # the function it stands in


Function = ast.FunctionDef | ast.AsyncFunctionDef
# An address or a SQL statement says what the code works on, so its text counts; other text does not.
ADDRESS_OR_SQL = re.compile(r"^(/\w|https?://)|\b(SELECT|INSERT INTO|UPDATE|FROM|JOIN)\s")
# Fields that say nothing about what the code does.
SILENT = {"annotation", "returns", "type_comment", "type_params", "ctx", "kind"}


def _bound(fn: Function, *, member: bool) -> set[str]:
    """The names a function gives itself: its own, arguments, what it assigns, and functions and classes inside it. A
    class's member calls itself as `self.name`; the bare name is another function's."""
    out = set[str]() if member else {fn.name}
    for node in ast.walk(fn):
        if isinstance(node, ast.arg):
            out.add(node.arg)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            out.add(node.id)
        elif isinstance(node, ast.alias) and node.asname:
            out.add(node.asname)
        elif isinstance(node, Function | ast.ClassDef | ast.ExceptHandler) and node is not fn and node.name:
            out.add(node.name)
    return out


def _is_text(node: ast.AST) -> bool:
    return isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)


def _is_self(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in {"self", "cls"}


def _shape(fn: Function, *, member: bool) -> tuple[int, str]:
    """The size of a function's tree and the tree as text, as second_copies.mjs writes one."""
    order = dict.fromkeys(_bound(fn, member=member), "")
    out: list[str] = []
    seen = size = 0

    def name(text: str) -> str:
        nonlocal seen
        if text not in order:
            return "#" if text.isupper() else text
        if not order[text]:
            order[text] = f"${seen}"
            seen += 1
        return order[text]

    def walk(node: ast.AST) -> None:
        nonlocal size
        size += 1
        if isinstance(node, ast.Name):
            out.append(name(node.id))
            return
        if isinstance(node, ast.Constant):
            known = node.value is None or isinstance(node.value, bool)
            known = known or (isinstance(node.value, str) and ADDRESS_OR_SQL.search(node.value) is not None)
            out.append(f"#{node.value if known else type(node.value).__name__}")
            return
        # A variable with a type hint is the same assignment as one without.
        out.append(f"({'Assign' if isinstance(node, ast.AnnAssign) else type(node).__name__}")
        for field, value in ast.iter_fields(node):
            if field in SILENT or (node is fn and field in {"name", "decorator_list"}):
                continue
            if isinstance(value, str):
                own = isinstance(node, ast.arg | Function | ast.ClassDef | ast.ExceptHandler)
                own = own or (isinstance(node, ast.alias) and field == "asname")
                if value == fn.name and field == "attr" and _is_self(node):
                    out.append("$own")
                else:
                    out.append(name(value) if own else f".{value}")
            elif isinstance(value, ast.AST):
                walk(value)
            elif isinstance(value, list):
                for item in cast(list[object], value):
                    if not isinstance(item, ast.AST):
                        out.append(str(item))
                    elif not _is_text(item):
                        walk(item)
        out.append(")")

    walk(fn)
    return size, " ".join(out)


def _python(root: Path, path: str) -> Iterator[Found]:
    try:
        tree = ast.parse((root / path).read_bytes())
    except (SyntaxError, ValueError) as e:
        raise CannotCheckError(f"{path} cannot be read as Python: {e}") from e

    def look(node: ast.AST, inside: str, around: Place | None) -> Iterator[Found]:
        for child in ast.iter_child_nodes(node):
            label, held = inside, around
            if isinstance(child, Function | ast.ClassDef):
                label = f"{inside}{child.name}."
            if isinstance(child, Function):
                size, text = _shape(child, member=isinstance(node, ast.ClassDef))
                place = Place(path, child.lineno, label[:-1])
                if size >= FLOOR:
                    held = place
                    yield Found(place, hashlib.sha256(text.encode()).hexdigest()[:16], around)
                else:
                    yield Found(place, None, around)
            yield from look(child, label, held)

    yield from look(tree, "", None)


def _scripts(root: Path, paths: list[str]) -> list[Found]:
    try:
        done = subprocess.run(
            ["node", str(READER), str(FLOOR), str(INLINE_FLOOR)],
            cwd=root,
            input="\n".join(paths),
            capture_output=True,
            text=True,
            check=False,
            timeout=TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CannotCheckError(f"the TypeScript reader did not finish: {e}") from e
    if done.returncode:
        said = [line for line in done.stderr.splitlines() if "Error: " in line] or [
            f"it ended with {done.returncode} and said nothing"
        ]
        hint = "; run `pnpm install`, then this check again" if "Cannot find module" in said[0] else ""
        raise CannotCheckError(f"the TypeScript reader failed: {said[0].partition('Error: ')[2] or said[0]}{hint}")
    out: list[Found] = []
    for line in done.stdout.splitlines():
        path, at, name, shape, around = json.loads(line)
        out.append(Found(Place(path, at, name), shape, Place(path, *around) if around else None))
    return out


def _files(root: Path) -> list[str]:
    """The code a person writes, by path from the root."""
    out: list[str] = []

    def unread(e: OSError) -> None:
        raise CannotCheckError(f"the folder {e.filename} cannot be read ({e.strerror}), so its code was not compared")

    for top in READ:
        for folder, inner, names in os.walk(root / top, onerror=unread):
            here = Path(folder).relative_to(root).as_posix()
            inner[:] = [d for d in inner if d not in LEFT_OUT and d[0] != "." and f"{here}/{d}" not in LEFT_OUT_PATHS]
            for name in names:
                file = Path(folder, name)
                if (
                    name.endswith((".py", *SCRIPTS))
                    and not TEST_FILE.search(name)
                    and file.is_file()
                    and _written(file)
                ):
                    out.append(f"{here}/{name}")
    return sorted(out)


def _written(file: Path) -> bool:
    """Whether a person writes the file: its first lines do not say a script does."""
    with file.open(encoding="utf-8", errors="replace") as lines:
        return not any(GENERATED.search(line) for _, line in zip(range(3), lines, strict=False))


def copies(root: Path) -> tuple[list[list[Place]], set[str]]:
    """The places that hold the same code, a list for each code, and the row of every function there is."""
    files = _files(root)
    if not files:
        raise CannotCheckError("no code was found to read, so nothing was compared")
    scripts = [f for f in files if f.endswith(SCRIPTS)]
    with ThreadPoolExecutor(1) as beside:
        reading = beside.submit(_scripts, root, scripts) if scripts else None
        found = [f for path in files if path.endswith(".py") for f in _python(root, path)]
        found += reading.result() if reading else []
    groups: dict[str, list[Found]] = defaultdict(list)
    for f in found:
        if f.shape:
            groups[f.shape].append(f)
    groups = {shape: fs for shape, fs in groups.items() if len(fs) > 1}
    held = {f.place: shape for shape, fs in groups.items() for f in fs}
    out: list[list[Place]] = []
    for fs in groups.values():
        # A function inside a copied one is copied with it, and is not named again.
        outer = {held.get(f.around) if f.around else None for f in fs}
        library = all(f.place.path.startswith(LIBRARY) for f in fs)
        if not library and (len(outer) > 1 or None in outer):
            out.append(sorted(f.place for f in fs))
    return sorted(out), {f.place.row for f in found}


@dataclass
class Compared:
    new: list[tuple[list[Place], list[Place]]]  # the unlisted places of one code, and the listed ones
    moved: list[list[tuple[str, str]]]  # for each block of the list: a row, and the row it is now
    gone: list[Counter[str]]  # for each block of the list: the rows that are no copy any more


def blocks_of(text: str) -> list[list[str]]:
    """The list's rows by block. A line that is no row fails: a conflict marker would otherwise read as one."""
    out: list[list[str]] = []
    for block in _paragraphs(text):
        rows = [line for line in block if not line.startswith("#")]
        for row in rows:
            path, _, name = row.partition(" ")
            if not path.startswith(tuple(f"{r}/" for r in READ)) or not name or name != name.strip():
                number = text.splitlines().index(row) + 1
                raise CannotCheckError(f"{LIST}:{number} is not a `<path> <function>` row: {row}")
        out.append(rows)
    return out


def _paragraphs(text: str) -> list[list[str]]:
    return [block.splitlines() for block in re.split(r"\n\s*\n", text.strip("\n"))]


def compare(root: Path, found: list[list[Place]], present: set[str], listed: list[list[str]]) -> Compared:
    """Each code found is held against one block of the list, the one it shares most rows with, so a row allows no
    other code. A block may serve two codes: its places were changed apart."""
    left = [Counter(block) for block in listed]
    result = Compared([], [[] for _ in listed], left)

    def follows(row: str, place: Place, *, any_name: bool, any_file: bool = True) -> bool:
        """Whether a row can be this place now: no function stands under it any more, and its file moved, or the one
        there has a new name or a class around it. `--commits` asks git about the file."""
        path, _, name = row.partition(" ")
        if row in present:
            return False
        if path == place.path:
            return any_name or name.rpartition(".")[2] == place.name.rpartition(".")[2]
        return any_file and not (root / path).exists() and (any_name or name == place.name)

    def shared(group: list[Place], block: Counter[str]) -> tuple[int, int, int]:
        same = sum((Counter(p.row for p in group) & block).values())
        moved = sum(any(follows(row, p, any_name=False) for row in +block) for p in group)
        named = sum(any(follows(row, p, any_name=True, any_file=False) for row in +block) for p in group)
        return same, moved, named

    for group in sorted(found, key=len, reverse=True):
        scores = [shared(group, block) for block in left]
        best = max(range(len(left)), key=lambda i: scores[i], default=None)
        block = Counter[str]() if best is None or not any(scores[best]) else left[best]
        waiting: list[Place] = []
        for place in group:
            if block[place.row] > 0:
                block[place.row] -= 1
            else:
                waiting.append(place)
        new = waiting
        # A row goes to a place of its own name first: a file that moved or a class around it, before a new name. A new
        # name in a new file is followed only while another place of the block stays as it is.
        for any_name in (False, True):
            if best is None:
                break
            any_file = not any_name or len(waiting) < len(group)
            unmatched, new = new, list[Place]()
            for place in unmatched:
                old = (+block).elements()
                was = next((row for row in old if follows(row, place, any_name=any_name, any_file=any_file)), None)
                if was is None:
                    new.append(place)
                else:
                    block[was] -= 1
                    result.moved[best].append((was, place.row))
        if new:
            result.new.append((new, [p for p in group if p not in new]))
    result.gone = [+block for block in left]
    return result


def rewritten(text: str, result: Compared) -> str:
    """The list without the gone rows and with the moved ones renamed; a block left with no row goes with its note."""
    kept: list[str] = []
    for block, moved, gone in zip(_paragraphs(text), result.moved, result.gone, strict=True):
        drop, follow, lines = gone.copy(), dict[str, list[str]](), list[str]()
        for old, now in moved:
            follow.setdefault(old, []).append(now)
        for line in block:
            if follow.get(line):
                lines.append(follow[line].pop())
            elif drop[line] > 0:
                drop[line] -= 1
            else:
                lines.append(line)
        if any(not n.startswith("#") for n in lines) or all(n.startswith("#") for n in block):
            kept.append("\n".join(lines))
    return "\n\n".join(kept) + "\n"


def advice(new: list[Place], old: list[Place]) -> str:
    places = "\n".join([*(f"  {p}" for p in new), *(f"  {p}, on the list" for p in old)])
    return (
        f"The same code is in more than one place:\n{places}\n"
        "  Keep one and use it from the others: extend it where they differ, and move it to a package or a shared "
        "component when one may not import the other.\n"
        f"  If each has to stay, add to {LIST}, under a `#` line with the reason (a maintainer's review accepts it):\n"
        + "\n".join(f"    {p.row}" for p in new)
    )


def check(root: Path, *, update: bool = False, seed: bool = False) -> int:
    file = root / LIST
    if seed and file.exists():
        raise CannotCheckError(f"{LIST} exists; `--update` lowers it")
    if not seed and not file.is_file():
        raise CannotCheckError(f"{LIST} is missing; take it back from the base branch")
    text = "" if seed else file.read_text()
    listed = blocks_of(text)
    found, present = copies(root)
    if seed:
        file.write_text(HEADER + "".join("\n" + "".join(f"{p.row}\n" for p in g) for g in found))
        print(f"check_second_copies: wrote {sum(map(len, found))} places of {len(found)} functions to {LIST}")
        return 0
    result = compare(root, found, present, listed)
    moved = [pair for block in result.moved for pair in block]
    gone = [row for block in result.gone for row in block.elements()]
    if update and (moved or gone):
        file.write_text(rewritten(text, result))
        print(f"check_second_copies: {len(moved)} rows renamed, {len(gone)} dropped from {LIST}")
    problems = [advice(new, old) for new, old in result.new]
    notes: list[str] = []
    if not update:
        lower = "run `uv run python scripts/check_second_copies.py --update` and commit the list"
        for old, now in moved:
            (path, _, name), (now_path, _, now_name) = old.partition(" "), now.partition(" ")
            why = "" if name == now_name else ", with the reason in a `#` line of the row's block"
            # In one file it is the function that was there; under another name in another file it can be a new copy.
            (notes if why == "" or path == now_path else problems).append(f"{old} is now {now}; {lower}{why}")
        notes += [f"{row} is no copy of its block's code any more; {lower}" for row in gone]
    if problems or notes:
        print("\n".join(problems + notes))
    stale = f"; {len(notes)} rows to update" if notes else ""
    if problems:
        renamed = len(problems) - len(result.new)
        print(f"check_second_copies: {len(result.new)} new copies, {renamed} with a new file and a new name{stale}")
        return 1
    print(f"check_second_copies: no new copy; {sum(map(len, found))} listed places of {len(found)} functions{stale}")
    return 0


Row = Callable[[str], str]  # a row of the list as the row it is counted as


def counted(text: str, row: Row) -> tuple[Counter[str], Counter[str]]:
    """Every row of the list `text`, and the ones in a block with no `#` line of words."""
    every: Counter[str] = Counter()
    bare: Counter[str] = Counter()
    for block in _paragraphs(text):
        rows = [row(line) for line in block if not line.startswith("#")]
        notes = [n for n in block if n.startswith("#") and n.strip("# ") and n not in HEADER.splitlines()]
        every.update(rows)
        bare.update([] if notes else rows)
    return every, bare


def without_reason(before: str, after: str, row: Row, stood: Callable[[str], int]) -> list[str]:
    """The rows `after` has and `before` has not, in a block with no `#` line of words, beyond what `stood` counts of
    the row in an earlier list: the revert of a change that removed a copy brings its rows as they were."""
    (was, was_bare), (now, now_bare) = counted(before, row), counted(after, row)
    added = (line for line in now if now[line] > was[line] and now_bare[line] > was_bare[line])
    return sorted(line for line in added if now[line] > stood(line))


def commits(root: Path, began: str) -> int:
    """The history check: a row added since the list began, unless git shows its file as the renamed file of a row."""

    def git(*args: str) -> str | None:
        try:
            done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
        except OSError as e:
            raise CannotCheckError(f"git did not start: {e}") from e
        return None if done.returncode else done.stdout

    if git("rev-parse", "--git-dir") is None:
        raise CannotCheckError(f"{root} is not a git repository, so the list's history is not here; run it in a clone")

    def lacks(sha: str) -> CannotCheckError:
        more = "run `git fetch --unshallow` first" if shallow else "its history was rewritten; clone it again"
        return CannotCheckError(f"this clone lacks the commit {sha[:9]} or a part of what follows it; {more}")

    shallow = (git("rev-parse", "--is-shallow-repository") or "").strip() == "true"
    start = baseline_history.history_start(began)
    if git("cat-file", "-e", f"{start}^{{commit}}") is None:
        if shallow or (git("rev-list", "--count", "HEAD") or "").strip() != "1":
            raise lacks(start)
        # verify-head's export of one commit: there is no history to read anywhere in it.
        print(f"check_second_copies: rows added to {LIST} NOT CHECKED: this checkout holds one commit and no history")
        return 0
    base = (git("merge-base", start, "HEAD") or "").strip()
    named = git("ls-tree", "--name-only", base, LIST) if base else None
    before = git("show", f"{base}:{LIST}") if named else None
    if named is None or (named and before is None):
        raise lacks(start)
    held = baseline_history.rows(before or "")
    listed = {r.partition(" ")[0] for r in held}
    # Every path one file has had, the newest first, under each of those paths. A move can land with the note alone,
    # before the start, so this reads from the list's beginning.
    had: dict[str, list[str]] = {}
    log_of = ("-c", "core.quotePath=false", "log", "--format=", "--name-status", "-M")
    if git("rev-list", "-1", f"{base}..HEAD", "--", LIST) != "":  # a commit changed the list, or git cannot say
        # A clone cut inside the range has a commit without a parent there, and what lies before that one is not seen.
        if shallow and git("rev-list", "--max-parents=0", f"{began}..HEAD") != "":
            raise lacks(began)
        # Raw paths: git writes one with a letter outside ASCII in quotes otherwise.
        read = (*log_of, "--reverse", "--topo-order")
        for since, until in ((began, base), (base, "HEAD")):
            left = set(had)
            if (log := git(*read, "--diff-filter=AR", f"{since}..{until}")) is None:
                raise lacks(began)
            for line in filter(None, log.splitlines()):
                _, *old, new = line.split("\t")
                # After the start, a new file changes nothing for a path the list has there, nor for one left since: an
                # older text of the list means the file that moved. A path left before the start is the new file's.
                if not old and until == "HEAD" and (new in listed or new not in left):
                    continue
                paths = had.setdefault(old[0], old) if old else []
                if new in (others := had.pop(new, [])):
                    others.remove(new)
                if old:
                    paths.insert(0, new)
                    had[new] = paths

    def row(line: str) -> str:
        """A row as it is counted: a moved file's under the path the list has at the start."""
        path, _, name = line.partition(" ")
        paths = had.get(path, [path])
        return next((r for p in (path, *paths) if (r := f"{p} {name}") in held), f"{paths[0]} {name}")

    def rows(text: str) -> Counter[str]:
        return Counter(row(line) for line in baseline_history.rows(text).elements())

    # No list at the start: this branch brings the first one, whose rows are the copies of that day.
    def stood(line: str) -> int:
        """How often the newest earlier list that has the row holds it without a reason, its file not moved since."""
        for sha in [*(git("rev-list", f"{began}..{base}", "--", LIST) or "").split(), began]:
            every, plain = counted(git("show", f"{sha}:{LIST}") or "", str)
            if every[line]:
                renames = (git(*log_of, "--diff-filter=R", f"{sha}..HEAD") or "").splitlines()
                return 0 if line.partition(" ")[0] in {r.split("\t")[1] for r in renames if r} else plain[line]
        return 0

    after = git("show", f"HEAD:{LIST}") or ""
    bare = [] if before is None else without_reason(before, after, row, stood)
    failed = [f"{r} has no reason; say in a `#` line of its block in {LIST} why the copy stays" for r in bare]
    failed += baseline_history.problems(root, began, [LIST], rows)
    print("\n".join(failed) if failed else baseline_history.outcome("check_second_copies"))
    return 1 if failed else 0


def main(argv: list[str], root: Path = ROOT, began: str = LIST_BEGAN) -> int:
    parser = argparse.ArgumentParser(description="fail on a second copy of a function or component")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--update", action="store_true", help="drop the rows of gone copies, follow a move or a new name")
    mode.add_argument("--seed", action="store_true", help="write the first list")
    mode.add_argument("--commits", action="store_true", help="fail on an added row without a reason or a review")
    args = parser.parse_args(argv)
    try:
        if args.commits:
            return commits(root, began)
        return check(root, update=args.update, seed=args.seed)
    except CannotCheckError as e:
        print(f"check_second_copies: NOT CHECKED: {e}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
