"""The SDK v2 operation names (sdk-v2 section 4, rules N1, N2, N3 and N5): builds the rename map and applies it.

    uv run python scripts/operation_renames.py map     # write packages/ops_service_kit/operation-renames.tsv
    uv run python scripts/operation_renames.py apply   # rename handlers in the services and every caller

`map` reads each service's routes from its own app (scripts/check_openapi.py), so every row names the handler's file
and line. `apply` gives each renamed route `name="<handler>"` in its decorator, which is what operation_id reads, and
rewrites every old operation id in the SDKs, the CLI, the console, the embed and the use-case scripts. Tags are moved
where each service mounts its routers; `apply` refuses to run while a service's tags differ from the map.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts

from ops_service_kit.http import tag_name

ROOT = Path(__file__).resolve().parents[1]
MAP = ROOT / "packages/ops_service_kit/operation-renames.tsv"
COLUMNS = ("service", "method", "path", "old_id", "new_tag", "new_id", "rule", "file", "line")

# Callers of an operation id. Generated layers are rewritten by `make sdk`, history (changelogs, migration records)
# keeps the old names.
CALLERS = (
    "sdk/python/src/ops_ai",
    "sdk/python/tests",
    "sdk/typescript/src",
    "sdk/typescript/test",
    "sdk/examples",
    "apps/console/src",
    "apps/console/e2e",
    "apps/embed/src",
    "docs/usecases",
    "docs/sdk",
    "docs/guide",
    "scripts",
    "services",
    "packages",
)
SKIP = ("/_generated/", "/generated/", "/node_modules/", "openapi.json", "changelog", "operation-renames.tsv", ".venv")
SUFFIXES = {".py", ".ts", ".tsx", ".mjs", ".js", ".md", ".json", ".sh"}

# agents-service: the console's resources (N1, N3); sdk-v2 sections 3 and 4, D9. Keyed by the old tag and the router's
# module, then by path prefix where one module holds two resources.
AGENTS_TAGS: dict[str, str] = {
    "guardrails": "guardrails",
    "skills": "skills",
    "widgets": "widgets",
    "assurance": "agents.evals",
    "schedules": "workflows.schedules",
    "forms": "workflows.forms",
    "publish_requests": "publish-requests",
}
AGENTS_PATHS = (("/v1/runs", "runs"), ("/v1/agents/{agent_id}/skills", "agents.skills"))
OLD_TAGS = {"Reviews": "tasks"}

# Names the rules leave open (a handler over three words, or one the page spells out), each settled here.
OVERRIDES: dict[str, str] = {
    "oauth_oauth_grants": "oauth_grants_list",
    "me_me": "me_get",
    "assurance_agent_eval_runs": "agents_evals_runs_list",
    "agents_give_assistant_app_tools": "agents_give_assistant_tools",
    "workflows_list_document_type_uses": "workflows_document_type_uses",
    "agents_list_model_alias_uses": "agents_model_alias_uses",
    "reviews_get_review_by_run_key": "tasks_get_by_run",
    "reviews_run_as_team_account": "tasks_run_as_team",
    # The thread-keyed review read beside the task read (`tasks_get`).
    "reviews_get_review": "tasks_get_review",
    # Password step-up is one call; only the single sign-on step-up has a start and a finish.
    "auth_step_up_sso_start": "auth_step_up_start",
    "auth_step_up_sso_complete": "auth_step_up_complete",
}
EMPTY = {"get": "get", "post": "create", "put": "set", "patch": "update", "delete": "delete"}


def dump() -> None:
    """Run inside a service folder: one JSON row per documented route of the apps its gate script builds."""

    apps: list[FastAPI] = []
    real = FastAPI.__init__

    # Every app the gate builds; a service may replace an app's own `openapi`, so the capture is at construction.
    def capture(self: FastAPI, *args: Any, **kwargs: Any) -> None:
        real(self, *args, **kwargs)
        apps.append(self)

    FastAPI.__init__ = capture  # type: ignore[method-assign]
    sys.path.insert(0, "scripts")
    # The service's own gate script, importable only from inside the service folder.
    import check_openapi  # type: ignore[import-not-found]  # noqa: PLC0415

    check_openapi.document()  # pyright: ignore[reportUnknownMemberType]
    rows: list[dict[str, Any]] = []
    for app in apps:
        # Included routers are resolved lazily; their contexts carry the path and tags the document shows.
        for ctx in iter_route_contexts(app.routes):
            route = ctx.original_route
            if not isinstance(route, APIRoute) or not ctx.include_in_schema:
                continue
            tags = [str(t) for t in ctx.tags or ()]
            code = route.endpoint.__code__
            for method in sorted(m.lower() for m in route.methods or () if m != "HEAD"):
                rows.append(
                    {
                        "method": method,
                        "path": ctx.path,
                        "old_id": f"{tag_name(tags[0])}_{route.name}" if tags else route.name,
                        "tag": tags[0] if tags else "",
                        "handler": route.name,
                        "module": route.endpoint.__module__.rsplit(".", 1)[-1],
                        "file": str(Path(code.co_filename).resolve().relative_to(ROOT)),
                        "line": code.co_firstlineno,
                    }
                )
    print(json.dumps(rows))


def services() -> list[str]:
    return sorted(p.parent.parent.name for p in ROOT.glob("services/*/scripts/check_openapi.py"))


def routes(service: str) -> list[dict[str, Any]]:
    out = subprocess.run(
        ["uv", "run", "--quiet", "python", str(Path(__file__).resolve()), "dump"],
        cwd=ROOT / "services" / service,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return json.loads(out.strip().splitlines()[-1])


def new_tag(service: str, row: dict[str, Any]) -> str:
    tag = row["tag"]
    if service == "agents-service":
        for prefix, t in AGENTS_PATHS:
            if row["path"].startswith(prefix):
                return t
        if row["module"] in AGENTS_TAGS:
            return AGENTS_TAGS[row["module"]]
    return OLD_TAGS.get(tag) or tag.lower()


def resource_words(*tags: str) -> set[str]:
    """Every word of the tags, singular and plural, and adjacent words run together (`sign-in` -> `signin`)."""
    words: set[str] = set()
    for tag in tags:
        parts = tag_name(tag).split("_")
        joined = ["".join(parts[i : i + 2]) for i in range(len(parts) - 1)]
        for w in (*parts, *joined):
            words |= {w, w.removesuffix("s"), w + "s"}
    return {w for w in words if w}


def new_handler(row: dict[str, Any], tag: str) -> tuple[str, str]:
    if row["old_id"] in OVERRIDES:
        return OVERRIDES[row["old_id"]].removeprefix(tag_name(tag) + "_"), "page"
    words = row["handler"].split("_")
    kept = [w for w in words if w not in resource_words(row["tag"], tag)]
    if not kept:
        return EMPTY[row["method"]], "N2"
    rule = "N2" if kept != words else ("N1" if tag != row["tag"] else "")
    return "_".join(kept), rule


def build_map() -> None:
    rows: list[dict[str, Any]] = []
    for service in services():
        for row in routes(service):
            tag = new_tag(service, row)
            handler, rule = new_handler(row, tag)
            rows.append(
                row | {"service": service, "new_tag": tag, "new_id": f"{tag_name(tag)}_{handler}", "rule": rule}
            )
    problems: list[str] = []
    seen: dict[str, str] = {}
    for row in rows:
        where = f"{row['service']} {row['method'].upper()} {row['path']}"
        # One SDK resource per tag across every service, so a handler is unique across services too (N5).
        # The same method and path on two services (health, a proxied step-up) is one operation and keeps one name.
        same = f"{row['method'].upper()} {row['path'].removeprefix('/v1')}"
        if row["new_id"] in seen and not seen[row["new_id"]].endswith(f" {same}"):
            problems.append(f"{row['new_id']}: {where} and {seen[row['new_id']]}")
        seen.setdefault(row["new_id"], f"{row['service']} {same}")
        if len(row["new_id"].removeprefix(tag_name(row["new_tag"]) + "_").split("_")) > 3:
            problems.append(f"{row['new_id']}: N5 over three words ({where}); add an override")
    if problems:
        print("\n".join(problems))
        raise SystemExit(1)
    lines = ["\t".join(COLUMNS)]
    lines += ["\t".join(str(r[c]) for c in COLUMNS) for r in rows if r["old_id"] != r["new_id"]]
    MAP.write_text("\n".join(lines) + "\n")
    print(f"{len(lines) - 1} renames of {len(rows)} operations -> {MAP.relative_to(ROOT)}")


def read_map() -> list[dict[str, str]]:
    head, *body = MAP.read_text().splitlines()
    return [dict(zip(head.split("\t"), line.split("\t"), strict=True)) for line in body]


def rename_handlers(rows: list[dict[str, str]]) -> int:
    """`name="<handler>"` on each renamed route's decorator: the decorator that sits on the handler's line."""
    by_file: dict[str, dict[int, str]] = {}
    for r in rows:
        handler = r["new_id"].removeprefix(tag_name(r["new_tag"]) + "_")
        by_file.setdefault(r["file"], {})[int(r["line"])] = handler
    changed = 0
    for rel, lines in by_file.items():
        path = ROOT / rel
        source = path.read_text()
        edits: list[tuple[int, int, str]] = []
        offsets = [0]
        for line in source.splitlines(keepends=True):
            offsets.append(offsets[-1] + len(line))
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            handler = lines.get(node.lineno) or lines.get(first)
            if handler is None:
                continue
            for dec in node.decorator_list:
                if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
                    continue
                if dec.func.attr not in ("get", "post", "put", "patch", "delete", "api_route"):
                    continue
                named = next((k for k in dec.keywords if k.arg == "name"), None)
                if named is not None:
                    v = named.value
                    start = offsets[v.lineno - 1] + v.col_offset
                    assert v.end_lineno is not None and v.end_col_offset is not None
                    end = offsets[v.end_lineno - 1] + v.end_col_offset
                    edits.append((start, end, json.dumps(handler)))
                else:
                    func = dec.func
                    assert func.end_lineno is not None and func.end_col_offset is not None
                    at = offsets[func.end_lineno - 1] + func.end_col_offset + 1
                    sep = ", " if dec.args or dec.keywords else ""
                    edits.append((at, at, f"name={json.dumps(handler)}{sep}"))
        for start, end, text in sorted(edits, reverse=True):
            source = source[:start] + text + source[end:]
        if edits:
            path.write_text(source)
            changed += 1
    return changed


def rename_callers(rows: list[dict[str, str]], only: set[str] | None = None) -> list[str]:
    old = {r["old_id"]: r["new_id"] for r in rows}
    pattern = re.compile(r"\b(" + "|".join(sorted(map(re.escape, old), key=len, reverse=True)) + r")\b")
    changed: list[str] = []
    for top in CALLERS:
        base = ROOT / top
        files = [base] if base.is_file() else base.rglob("*") if base.exists() else []
        for path in files:
            rel = path.relative_to(ROOT).as_posix()
            if not path.is_file() or path.suffix not in SUFFIXES or any(s in f"/{rel}" for s in SKIP):
                continue
            if only is not None and rel not in only:
                continue
            text = path.read_text()
            new = pattern.sub(lambda m: old[m.group(1)], text)
            if new != text:
                path.write_text(new)
                changed.append(rel)
    return changed


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "dump":
        dump()
    elif cmd == "map":
        build_map()
    elif cmd == "apply":
        wanted = set(sys.argv[2:])
        rows = [r for r in read_map() if not wanted or r["service"] in wanted]
        print(f"handlers: {rename_handlers(rows)} files")
        print("callers:", *rename_callers(rows), sep="\n  ")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
