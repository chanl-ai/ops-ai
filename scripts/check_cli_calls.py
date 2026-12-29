"""Refuses a command of `opsai` that calls a service address itself instead of the client's methods (docs/architecture/
standards/console-and-sdk.md, UI7).

  python3 scripts/check_cli_calls.py              # exit 1 on a new call, or on a listed one that is gone
  python3 scripts/check_cli_calls.py --commits    # exit 1 when a commit raised the list without a maintainer's review

Reads `sdk/python/src/ops_ai/cli.py` and every file under `_cli/`, as code: what sends a request is looked for, never
an address. So a `/v1/...` path in a comment or a help text is nothing, and a call is found however its address was
made: in parts, from a setting or from a variable. A direct call is one of:

  - a sender of an HTTP library or a socket (`httpx.get`, `httpx.Client`, `urllib.request.urlopen`; SENDERS), under any
    imported name, or under its own name out of another module of `ops_ai` (`from .._transport import httpx`), called or
    handed on. An error a command catches, a status code or a limit is no call;
  - the client's own pipe: its transport (`ops._t`), its transport class out of any module of `ops_ai`, or a sender or
    address helper imported from `ops_ai._transport` (the paging helpers there take a client method, so they are no
    call);
  - `curl` or `wget` as the name of a program, alone or at the start of a shell line.

What only reads like one is let through: the word `curl` where a command names a choice, compares it or prints it; a
client or a transport named as a type in an annotation, in Python's own `isinstance` or `issubclass`, or in
`typing.cast`; and a `_t` that a class sets to a value of its own and calls nothing on. A constant or a table that holds
`curl` counts, since another file may start what it names. Refused although harmless: a client's type used in any other
way (`ClientT = httpx.Client`, the bound of a `TypeVar`, a `case`), and a thing of `ops_ai` that has a library's name
(`from .common import requests`) or is called `Transport`.

A generated operation (`ops.raw.<service>.<operation>`) goes through the client and is not counted. Not seen: a library
that LIBRARIES does not name or that another module of `ops_ai` renamed, `from ... import *` of
such a module, a sender in another SDK module that a command calls, a shell line with `curl` in it that is put in a
variable first or comes after another word, a shell script with `curl` on its second line, `curl.exe`, a program a
person picks with an option, a client that is handed in already made, a transport that is kept under another name and
put back later, and a name made at run time (`getattr(ops, "_t")`).

The calls that exist are counted per file in `sdk/python/cli-calls-baseline.txt` as `<count> <path>`, which only
falls. The test is scripts/tests/test_check_cli_calls.py.
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import baseline_history
from check_config_literals import Scope

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "sdk/python/src/ops_ai"
BASELINE = "sdk/python/cli-calls-baseline.txt"
# The last commit of develop before the list existed; a commit after it that raises a row needs a maintainer's review.
BASELINE_BEGAN = "bb8a73605317a198bde4faa05c5f2d24c975cdb8"
LIBRARIES = ("httpx", "httpcore", "requests", "aiohttp", "urllib3", "urllib.request", "http.client", "socket")
SENDERS = re.compile(
    r"^(get|post|put|patch|delete|head|options|request|stream|Request|(Async)?Client|(Async)?HTTPTransport|[sS]ession"
    r"|ClientSession|\w*(Pool|ProxyManager|PoolManager|HTTPS?Connection)|connection_from_url|urlopen|urlretrieve"
    r"|build_opener|install_opener|OpenerDirector|socket|create_connection)$"
)
# A library in a full name: the name's start, or a part of a module of this package (`ops_ai._transport.httpx.get`).
LIBRARY = re.compile(rf"^(?:ops_ai\.(?:\w+\.)*?)?({'|'.join(map(re.escape, LIBRARIES))})(?:\.(.*))?$", re.S)
TRANSPORT = "ops_ai._transport"
TRANSPORT_CLASSES = ("Transport", "AsyncTransport")
TRANSPORT_SENDERS = (*TRANSPORT_CLASSES, "Operation", "PREFIX")
PROGRAM = re.compile(r"^(?:\S*/)?(curl|wget)$")
SHELL_LINE = re.compile(r"(?:^|[|;&(]\s*)(?:[^\s|;&(]*/)?(curl|wget)\s")
# Calls that show a word, compare it or offer it as a choice; none of them starts a program.
WORDS = ("add_argument", "add_parser", "emit", "print", "startswith")
STARTERS = ("subprocess.", "os.system", "os.popen", "asyncio.create_subprocess")
FIX = (
    "call a method of the client (ops.<noun>.<verb>, or ops.raw.<service>.<operation>), "
    "and add it to the SDK first when it is missing"
)


def _module(node: ast.ImportFrom, package: str) -> str:
    """The full name of the module a `from ... import` in `package` reads."""
    parts = package.split(".")
    start = parts[: len(parts) + 1 - node.level] if node.level else []
    return ".".join([*start, *filter(None, [node.module])])


def scope_of(tree: ast.Module, package: str) -> Scope:
    """The names a file of `package` imports, its relative imports read as the full names they stand for."""
    scope = Scope(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level:
            scope.imports.update({a.asname or a.name: f"{_module(node, package)}.{a.name}" for a in node.names})
    return scope


def _sends(name: str) -> bool:
    """Whether a full name stands for something that sends: a whole library handed on counts, since nothing says what is
    then called on it."""
    if library := LIBRARY.match(name):
        rest = library[2]
        return not rest or any(SENDERS.match(part) for part in rest.split("."))
    if name == "asyncio.open_connection":
        return True
    if name.startswith(f"{TRANSPORT}."):
        first = name.removeprefix(f"{TRANSPORT}.").split(".")[0]
        return first.startswith("_") or first in TRANSPORT_SENDERS or first == "*"
    package, *parts = name.split(".")
    return package == "ops_ai" and any(part in TRANSPORT_CLASSES for part in parts)


def _names(node: ast.AST) -> Iterator[ast.Name | ast.Attribute | ast.Call]:
    """Every name read in the code, a dotted one once and whole, and every call."""
    if isinstance(node, ast.Attribute):
        yield node
        base: ast.AST = node
        while isinstance(base, ast.Attribute):
            base = base.value
        if not isinstance(base, ast.Name):
            yield from _names(base)
        return
    if isinstance(node, ast.Name | ast.Call):
        yield node
    for child in ast.iter_child_nodes(node):
        yield from _names(child)


def _loads_library(node: ast.Call, scope: Scope) -> str | None:
    """The library `importlib.import_module("httpx")` or `__import__("httpx")` names."""
    first = node.args[0] if node.args else None
    if scope.dotted(node.func) in ("importlib.import_module", "__import__") and isinstance(first, ast.Constant):
        return str(first.value) if LIBRARY.match(str(first.value)) else None
    return None


def _bound(scope: ast.AST) -> set[str]:
    """The names a file, or a function in it, gives a meaning of its own: a function, a class, a parameter or a value,
    without those of the classes and functions inside it."""
    out = {node.arg for node in ast.walk(getattr(scope, "args", ast.Pass())) if isinstance(node, ast.arg)}
    todo = list(ast.iter_child_nodes(scope))
    while todo:
        node = todo.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            out.add(node.name)
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            out.add(node.id)
        todo.extend(ast.iter_child_nodes(node) if not isinstance(node, ast.Lambda) else [])
    return out


def _calls(node: ast.AST, own: set[str]) -> Iterator[tuple[ast.Call, set[str]]]:
    """Every call, with the names that have a meaning of the file's own where it stands."""
    if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
        own = own | _bound(node)
    if isinstance(node, ast.Call):
        yield node, own
    for child in ast.iter_child_nodes(node):
        yield from _calls(child, own)


def _in_types(tree: ast.Module, scope: Scope) -> set[ast.AST]:
    """What is written as a type (`c: httpx.Client`, `isinstance(c, httpx.Client)`, `cast(httpx.Client, c)`), which
    sends nothing; a call inside one still runs."""
    types: list[ast.AST | None] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.arg | ast.AnnAssign):
            types.append(node.annotation)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            types.append(node.returns)
    for call, own in _calls(tree, set()):
        # Python's own; another function of the same name may call what it is given.
        if ast.unparse(call.func).split(".")[0] not in own:
            called = scope.dotted(call.func).removeprefix("builtins.")
            types += call.args[:1] if called == "typing.cast" else []
            types += call.args[1:] if called in ("isinstance", "issubclass") else []
    out: set[ast.AST] = set()
    while types:
        node = types.pop()
        if node is not None and not isinstance(node, ast.Call):
            out.add(node)
            types.extend(ast.iter_child_nodes(node))
    return out


def _of_class(held: ast.ClassDef) -> Iterator[ast.AST]:
    """What belongs to this class and not to one written inside it."""
    todo: list[ast.AST] = list(held.body)
    while todo:
        node = todo.pop()
        if not isinstance(node, ast.ClassDef):
            yield node
            todo.extend(ast.iter_child_nodes(node))


def _own_t(tree: ast.Module, scope: Scope) -> set[ast.AST]:
    """Each `self._t` of a class that only ever sets it to a value of its own (`self._t = 1`). A value made from a name
    the file does not import may be the client's transport, and so may one that arrives in any other way than a plain
    assignment. A call on one (`self._t.http.get`) is a name of its own and stays."""
    out: set[ast.AST] = set()
    for held in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        inside = list(_of_class(held))
        uses = [n for n in inside if isinstance(n, ast.Attribute) and ast.unparse(n) == "self._t"]
        odd = {n for n in uses if isinstance(n.ctx, ast.Store)}
        values: list[ast.AST] = []
        for node in inside:
            targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
            in_body = node in held.body and any(isinstance(n, ast.Name) and n.id == "_t" for n in targets)
            if isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign) and (odd.intersection(targets) or in_body):
                odd.difference_update(targets)
                values += [node.value] if node.value else []
        names = [n.id for value in values for n in ast.walk(value) if isinstance(n, ast.Name)]
        by_name = any(isinstance(n, ast.Constant) and n.value == "_t" for n in inside)
        if values and not odd and not by_name and all(n in scope.imports or n in scope.modules for n in names):
            out.update(uses)
    return out


def _only_a_word(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """Whether a `curl` is only a word where it stands: offered as a choice, compared, printed or looked up. One that is
    given a name is not, since whoever reads the name may start it."""
    child, parent = node, parents.get(node)
    while isinstance(parent, ast.List | ast.Tuple | ast.Set):
        child, parent = parent, parents.get(parent)
    match parent:
        case ast.Compare() | ast.MatchValue():
            return True
        case ast.Subscript():
            return child is parent.slice
        case ast.keyword():
            call = parents.get(parent)
            return parent.arg in ("choices", "default") and isinstance(call, ast.Call) and _called(call) in WORDS
        case ast.Call():
            return _called(parent) in WORDS
        case _:
            return False


def _called(call: ast.Call) -> str:
    return ast.unparse(call.func).rpartition(".")[2]


def direct_calls(source: str, package: str) -> list[tuple[int, str]]:
    """Each (line, what sends) in one file of the command line; `package` is the one the file is a module of."""
    tree = ast.parse(source)
    scope = scope_of(tree, package)
    found: set[tuple[int, str]] = set()
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    harmless = _in_types(tree, scope) | _own_t(tree, scope)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.names[0].name == "*":
            every = _module(node, package)
            if LIBRARY.match(every) or _sends(f"{every}.*"):
                found.add((node.lineno, f"{every}.*"))
        # The name of the program, in the call that starts it or in a list or a constant made before.
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and (program := PROGRAM.match(node.value)):
            word = node in harmless or _only_a_word(node, parents)
            found.update([] if word else [(node.lineno, program.group(1))])
    for node in _names(tree):
        if isinstance(node, ast.Call):
            words = [c.value for c in ast.walk(node) if isinstance(c, ast.Constant) and isinstance(c.value, str)]
            if scope.dotted(node.func).startswith(STARTERS):
                found.update((node.lineno, line.group(1)) for w in words if (line := SHELL_LINE.search(w)))
            if library := _loads_library(node, scope):
                found.add((node.lineno, library))
            continue
        if node in harmless:
            continue
        name = scope.dotted(node)
        written = ast.unparse(node)
        first, *attributes = written.split(".")
        # `requests.append(x)` on a list of that name is no library: the name has to be imported.
        library = (first in scope.imports or first in scope.modules) and _sends(name)
        if library or (isinstance(node, ast.Attribute) and "_t" in attributes):
            found.add((node.lineno, written))
    return sorted(found)


def command_files(root: Path) -> list[Path]:
    package = root / PACKAGE
    files = [package / "cli.py", *sorted((package / "_cli").rglob("*.py"))]
    if len(files) < 2 or not files[0].is_file():
        raise SystemExit(f"check-cli-calls: no command line under {PACKAGE}, so nothing was checked")
    return files


def problems(root: Path) -> tuple[list[str], int]:
    """What fails, and how many listed calls remain."""
    listed = root / BASELINE
    if not listed.is_file():
        raise SystemExit(f"check-cli-calls: {BASELINE} is missing, so nothing says which calls are known")
    allowed = baseline_history.rows(listed.read_text(encoding="utf-8"))
    total = sum(allowed.values())
    out: list[str] = []
    for file in command_files(root):
        path = file.relative_to(root).as_posix()
        package = ".".join(file.parent.relative_to(root / PACKAGE.rpartition("/")[0]).parts)
        calls = direct_calls(file.read_text(encoding="utf-8"), package)
        known = allowed.pop(path, 0)
        if len(calls) > known:
            out += [
                f"{path}:{line}: `{what}` calls a service itself ({known} allowed here): {FIX}" for line, what in calls
            ]
        elif len(calls) < known:
            fix = f"lower its row to {len(calls)}" if calls else "delete its row"
            out.append(f"{BASELINE}: {path} is listed with {known} and has {len(calls)}: {fix}")
    out += [f"{BASELINE}: {path} is no file of the command line: delete its row" for path in allowed]
    return out, total


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="a command of opsai that calls a service address itself")
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--commits", action="store_true")
    args = ap.parse_args(argv)
    if args.commits:
        start = baseline_history.history_start(BASELINE_BEGAN)
        known = subprocess.run(
            ["git", "cat-file", "-e", f"{start}^{{commit}}"], cwd=args.root, capture_output=True, check=False
        )
        if known.returncode:
            print(f"check-cli-calls: not checked, this copy lacks the history of {BASELINE}")
            return 0
        rises = baseline_history.problems(args.root, BASELINE_BEGAN, [BASELINE])
        print("\n".join(rises) or baseline_history.outcome("check-cli-calls"))
        return 1 if rises else 0
    found, listed = problems(args.root)
    for line in found:
        print(line)
    print(f"check-cli-calls: {len(found)} problem(s), {listed} known call(s) in the list")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
