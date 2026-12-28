"""Every hand-written call of a route gives its generated operation the arguments it takes. The nouns hold the
operations as `Any`, so a type check sees neither a body left out nor one a route does not take, and the call raises
`TypeError` only when somebody makes it."""

from __future__ import annotations

import ast
import importlib
import inspect
from pathlib import Path
from typing import Any

import ops_ai

PACKAGE = Path(ops_ai.__file__).parent
SERVICES = sorted(p.parent.name for p in (PACKAGE / "_generated").glob("*/operations.py"))


def operations() -> dict[tuple[str, str], Any]:
    found: dict[tuple[str, str], Any] = {}
    for service in SERVICES:
        generated = importlib.import_module(f"ops_ai._generated.{service}.operations").Operations
        found |= {(service, name): f for name, f in vars(generated).items() if inspect.isfunction(f)}
    return found


def test_every_hand_written_call_fits_its_operation() -> None:
    known, wrong, seen = operations(), [], 0
    for path in sorted(p for p in PACKAGE.rglob("*.py") if "_generated" not in p.parts):
        for call in ast.walk(ast.parse(path.read_text())):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
                continue
            # `raw.<service>.<operation>(...)`, or a service held in a variable of its own.
            on, name = call.func.value, call.func.attr
            service = on.attr if isinstance(on, ast.Attribute) else None
            taken = [f for (s, n), f in known.items() if n == name and (s == service or isinstance(on, ast.Name))]
            if not taken:
                continue
            seen += 1
            named = {k.arg: None for k in call.keywords if k.arg}
            spread = len(named) < len(call.keywords) or any(isinstance(a, ast.Starred) for a in call.args)
            signature = inspect.signature(taken[0])
            try:
                (signature.bind_partial if spread else signature.bind)(None, *call.args, **named)
            except TypeError as e:
                wrong.append(f"{path.relative_to(PACKAGE)}:{call.lineno} {name}: {e}")
    assert seen > 300
    assert wrong == []
