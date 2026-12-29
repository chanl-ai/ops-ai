"""Refuses a command of `opsai` that calls a service address itself instead of the client's methods (docs/architecture/
standards/console-and-sdk.md, UI7).

  python3 scripts/check_cli_calls.py              # exit 1 on a new call, or on a listed one that is gone
  python3 scripts/check_cli_calls.py --commits    # exit 1 when a commit raised the list without a maintainer's review

Reads `sdk/python/src/ops_ai/cli.py` and every file under `_cli/`, as code: what sends a request is looked for, never
an address. So a `/v1/...` path in a comment or a help text is nothing, and a call is found however its address was
made: in parts, from a setting or from a variable. A direct call is one of:

  - a sender of an HTTP library or a socket (`httpx.get`, `httpx.Client`, `urllib.request.urlopen`; SENDERS), under any
    imported name, called or handed on. An error a command catches, a status code or a limit is no call;
  - the client's own pipe: its transport (`ops._t`), or a sender or address helper imported from `ops_ai._transport`
    (the paging helpers there take a client method, so they are no call);
  - `curl` or `wget` as the name of a program, alone or at the start of a shell line.

A generated operation (`ops.raw.<service>.<operation>`) goes through the client and is not counted. Not seen: a library
that LIBRARIES does not name, a sender in another SDK module that a command calls, a shell line with `curl` in it that
is put in a variable first or comes after another word, and a name made at run time.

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
TRANSPORT = "ops_ai._transport"
TRANSPORT_SENDERS = ("Transport", "AsyncTransport", "Operation", "PREFIX")
PROGRAM = re.compile(r"^(?:\S*/)?(curl|wget)$")
SHELL_LINE = re.compile(r"(?:^|[|;&(]\s*)(?:\S*/)?(curl|wget)\s")
STARTERS = ("subprocess.", "os.system", "os.popen", "asyncio.create_subprocess")
FIX = (
    "call a method of the client (ops.<noun>.<verb>, or ops.raw.<service>.<operation>), "
    "and add it to the SDK first when it is missing"
)


def scope_of(tree: ast.Module, package: str) -> Scope:
    """The names a file of `package` imports, its relative imports read as the full names they stand for."""
    scope = Scope(tree)
    parts = package.split(".")
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level:
            module = ".".join([*parts[: len(parts) + 1 - node.level], *filter(None, [node.module])])
            scope.imports.update({a.asname or a.name: f"{module}.{a.name}" for a in node.names})
    return scope


def _library(name: str) -> str | None:
    return next((lib for lib in LIBRARIES if name == lib or name.startswith(f"{lib}.")), None)


def _sends(name: str) -> bool:
    """Whether a full name stands for something that sends: a whole library handed on counts, since nothing says what is
    then called on it."""
    if lib := _library(name):
        rest = name.removeprefix(lib).strip(".")
        return not rest or any(SENDERS.match(part) for part in rest.split("."))
    if name == "asyncio.open_connection":
        return True
    if name.startswith(f"{TRANSPORT}."):
        first = name.removeprefix(f"{TRANSPORT}.").split(".")[0]
        return first.startswith("_") or first in TRANSPORT_SENDERS or first == "*"
    return False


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
        return _library(str(first.value))
    return None


def direct_calls(source: str, package: str) -> list[tuple[int, str]]:
    """Each (line, what sends) in one file of the command line; `package` is the one the file is a module of."""
    tree = ast.parse(source)
    scope = scope_of(tree, package)
    found: set[tuple[int, str]] = set()
    if (every := scope.imports.get("*")) and (_library(every) or _sends(every)):
        found.update(
            (n.lineno, every) for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.names[0].name == "*"
        )
    for node in ast.walk(tree):
        # The name of the program, in the call that starts it or in a list or a constant made before.
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and (program := PROGRAM.match(node.value)):
            found.add((node.lineno, program.group(1)))
    for node in _names(tree):
        if isinstance(node, ast.Call):
            words = [c.value for c in ast.walk(node) if isinstance(c, ast.Constant) and isinstance(c.value, str)]
            if scope.dotted(node.func).startswith(STARTERS):
                found.update((node.lineno, line.group(1)) for w in words if (line := SHELL_LINE.search(w)))
            if library := _loads_library(node, scope):
                found.add((node.lineno, library))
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
