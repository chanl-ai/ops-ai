"""Code tools: `@tool` marks a Python function, and `publish(ops, fn)` uploads it as a code tool that runs in the
platform's sandbox. The plugin SDK re-exports the same decorator, so a plugin tool and an uploaded one share it.

The sandbox runs the uploaded text as one module with the standard library only, and calls its entry point with the
whole input as one dictionary. So the upload carries the function, the import lines it uses and a two-line adapter
that spreads the dictionary into the parameters; a function that reads anything else defined beside it is refused
before any request, because that name would not exist at run time. Imports are checked by the tools service against
the sandbox's own build (422 `import_not_available`)."""

from __future__ import annotations

import ast
import builtins
import inspect
import textwrap
import types
import typing
from collections.abc import Callable
from typing import Any, TypeVar, cast

F = TypeVar("F", bound=Callable[..., Any])
MARK = "__ops_tool__"
ENTRY = "_entry"
# The JSON schema type each allowed parameter hint becomes on the tool's input.
HINTS: dict[type, str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
}


def tool(fn: F | None = None, *, access: str = "read") -> Any:  # noqa: UP047 - the SDK runs on 3.11
    """Marks a function as a tool with its access class (read or write): `@tool` or `@tool(access="write")`. For a
    plugin, the manifest's tool entry must name the same class, so the class the gateway enforces is declared twice and
    checked to agree."""

    def mark(f: F) -> F:
        setattr(f, MARK, {"access": access})
        return f

    return mark(fn) if fn is not None else mark


class ToolRefused(ValueError):
    """The function cannot run in the sandbox as written; nothing was sent."""


def _function_node(source: str, name: str) -> ast.FunctionDef:
    node = ast.parse(source).body[0]
    if not isinstance(node, ast.FunctionDef) or node.name != name:
        raise ToolRefused(f"{name} must be a plain def function.")
    return node


def _free_names(node: ast.FunctionDef) -> list[str]:
    """Names the function reads that it neither takes nor binds itself, in order of first use."""
    bound = {a.arg for a in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]}
    bound |= {a.arg for a in (node.args.vararg, node.args.kwarg) if a is not None}
    read: list[str] = []
    # The decorators are not uploaded, so what they read is not needed at run time; the annotations are, as the def
    # line evaluates them.
    sent = ast.FunctionDef(**{**{f: getattr(node, f) for f in node._fields}, "decorator_list": []})
    for n in ast.walk(sent):
        if isinstance(n, ast.Name):
            (read if isinstance(n.ctx, ast.Load) else []).append(n.id)
            if not isinstance(n.ctx, ast.Load):
                bound.add(n.id)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n is not sent:
            bound.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            bound |= {(a.asname or a.name).split(".")[0] for a in n.names}
        elif isinstance(n, ast.ExceptHandler) and n.name:
            bound.add(n.name)
        elif isinstance(n, ast.arg):
            bound.add(n.arg)
    return [r for r in dict.fromkeys(read) if r not in bound and not hasattr(builtins, r)]


def _module_imports(fn: Callable[..., Any]) -> dict[str, str]:
    """Each name a top-level import of the function's module binds, with that import's line."""
    module = inspect.getmodule(fn)
    if module is None:
        return {}
    try:
        tree = ast.parse(inspect.getsource(module))
    except (OSError, TypeError):
        return {}
    lines: dict[str, str] = {}
    for n in tree.body:
        if isinstance(n, ast.Import):
            for a in n.names:
                lines[(a.asname or a.name).split(".")[0]] = f"import {a.name}" + (f" as {a.asname}" if a.asname else "")
        elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0 and n.module != "__future__":
            for a in n.names:
                lines[a.asname or a.name] = f"from {n.module} import {a.name}" + (f" as {a.asname}" if a.asname else "")
    return lines


def _schema_type(name: str, hint: Any) -> str:
    # `T | None` is T that may be left out.
    if typing.get_origin(hint) in (typing.Union, types.UnionType):
        rest = [a for a in typing.get_args(hint) if a is not type(None)]
        hint = rest[0] if len(rest) == 1 else None
    base = typing.get_origin(hint) or hint
    kind = HINTS.get(base) if isinstance(base, type) else None
    if kind is None:
        raise ToolRefused(f"Parameter {name} needs a type hint of str, int, float, bool, list or dict.")
    return kind


def code_body(fn: Callable[..., Any]) -> dict[str, Any]:
    """The CodeOperationIn body for `fn`: its source without decorators, the imports it uses and the adapter, and one
    input field per parameter. Raises ToolRefused, before any request, for what the sandbox could not run."""
    name = fn.__name__
    source = textwrap.dedent(inspect.getsource(fn))
    node = _function_node(source, name)
    text = "\n".join(source.splitlines()[node.lineno - 1 :])
    imports = _module_imports(fn)
    used: list[str] = []
    for free in _free_names(node):
        if free == name:
            continue
        if free not in imports:
            raise ToolRefused(
                f"{name} reads {free}, which is defined beside it; a code tool runs alone, so keep it inside the "
                "function or import it inside the function."
            )
        used.append(imports[free])
    hints = typing.get_type_hints(fn)
    fields: list[dict[str, Any]] = []
    for p in inspect.signature(fn).parameters.values():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            raise ToolRefused(f"{name} takes *{p.name}; a code tool takes named parameters only.")
        fields.append(
            {"name": p.name, "type": _schema_type(p.name, hints.get(p.name)), "required": p.default is p.empty}
        )
    adapter = f"def {ENTRY}(input):\n    return {name}(**(input or {{}}))\n"
    head = "\n".join(dict.fromkeys(used))
    doc = (inspect.getdoc(fn) or "").split("\n\n")[0].replace("\n", " ").strip()
    mark = cast(dict[str, str], getattr(fn, MARK, None) or {})
    return {
        "name": name,
        "description": doc,
        "access": mark.get("access", "read"),
        "input": fields,
        "code": {
            "source": (f"{head}\n\n\n" if head else "") + text.rstrip() + "\n\n\n" + adapter,
            "entry": ENTRY,
            "bindings": [],
            "secrets": [],
        },
    }


def _code_module(found: dict[str, Any], name: str) -> dict[str, Any] | None:
    return next((m for m in cast(list[dict[str, Any]], found.get("data") or []) if m.get("name") == name), None)


def _upload(fn: Callable[..., Any], name: str | None, refused: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """The body sent and the module's name; secrets and calls to other tools are refused here, before any request."""
    if refused:
        raise ToolRefused(f"publish takes no {', '.join(sorted(refused))}: an uploaded function has no secrets.")
    return code_body(fn), name or fn.__name__.replace("_", "-")


def _new_module(name: str, body: dict[str, Any]) -> dict[str, Any]:
    display = name.replace("-", " ").capitalize()
    return {"name": name, "displayName": display, "type": "code", "endpoint": "", "function": body}


def _changed(body: dict[str, Any]) -> dict[str, Any]:
    return {"code": body["code"], "input": body["input"], "description": body["description"]}


_LISTED = {"type": ["code"], "page_size": 50}


def publish(
    raw: Any, fn: Callable[..., Any], *, name: str | None = None, note: str = "", **refused: Any
) -> dict[str, Any]:
    """Uploads `fn` as a code tool and publishes a version: the first upload makes a code module named `name` (the
    function's name with dashes), a later one changes that module's function. Answers the module id, the version and
    its status (`published`, or `in_review` when the team reviews new tools). Secrets and calls to other tools are not
    part of an upload; asking for them is refused before any request."""
    body, module_name = _upload(fn, name, refused)
    existing = _code_module(raw.tools.tool_modules_list(search=module_name, **_LISTED), module_name)
    if existing is None:
        made = cast(dict[str, Any], raw.tools.tool_modules_create(_new_module(module_name, body)))
        # A new module's first version is its draft, which goes to a review as a whole; there is no change to publish.
        out = cast(dict[str, Any], raw.tools.tool_modules_request_review(str(made["id"]), {"note": note or "New"}))
        return _answer(str(made["id"]), out)
    module_id = str(existing["id"])
    detail = cast(dict[str, Any], raw.tools.tool_modules_get(module_id))
    op = next(o for o in detail["operations"] if o["name"] == body["name"])
    raw.tools.tool_modules_update_operation(module_id, str(op["id"]), _changed(body))
    out = cast(
        dict[str, Any], raw.tools.tool_modules_publish_version(module_id, {"note": note or f"Uploaded {fn.__name__}"})
    )
    return _answer(module_id, out)


async def publish_async(
    raw: Any, fn: Callable[..., Any], *, name: str | None = None, note: str = "", **refused: Any
) -> dict[str, Any]:
    """`publish` on the async client's transport: the same requests in the same order, each awaited."""
    body, module_name = _upload(fn, name, refused)
    existing = _code_module(await raw.tools.tool_modules_list(search=module_name, **_LISTED), module_name)
    if existing is None:
        made = cast(dict[str, Any], await raw.tools.tool_modules_create(_new_module(module_name, body)))
        out = cast(
            dict[str, Any], await raw.tools.tool_modules_request_review(str(made["id"]), {"note": note or "New"})
        )
        return _answer(str(made["id"]), out)
    module_id = str(existing["id"])
    detail = cast(dict[str, Any], await raw.tools.tool_modules_get(module_id))
    op = next(o for o in detail["operations"] if o["name"] == body["name"])
    await raw.tools.tool_modules_update_operation(module_id, str(op["id"]), _changed(body))
    out = cast(
        dict[str, Any],
        await raw.tools.tool_modules_publish_version(module_id, {"note": note or f"Uploaded {fn.__name__}"}),
    )
    return _answer(module_id, out)


def _answer(module_id: str, detail: dict[str, Any]) -> dict[str, Any]:
    versions = cast(list[dict[str, Any]], detail.get("versions") or [{}])
    newest = max(versions, key=lambda v: tuple(int(p) for p in str(v.get("version") or "0").split(".") if p.isdigit()))
    return {"moduleId": module_id, "version": newest.get("version"), "status": newest.get("status")}
